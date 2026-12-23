"""What every deployed Databricks host does between start and stop, whoever owns the HTTP app."""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from batten.asgi import transfer_route
from batten.capabilities import HostCapabilities
from batten.contracts import Actor, Execution, HostConfig, HostServices
from batten.hosting.local.artifacts import LocalObservations, warn_refused
from batten.model import parse_aliases
from batten.postgres import StoreFamily
from batten.postgres.identity import PostgresPeopleSeen
from batten.postgres.invitations import PostgresInvitations
from batten.postgres.permissions import LedgerKeys
from batten.postgres.transfers import PostgresTransferTokens
from batten.runtime import Host, create_host
from batten.umf_postgres.hosted import HostedConnection, connected
from starlette.requests import Request
from starlette.routing import BaseRoute

from ._admission import Door, FirstAdmissions
from ._agent_store import opened_agent_store
from ._agents import agent_route, check_agents, opened_agents
from ._capabilities import (
    DatabricksBindings,
    check_bindings,
    effective_bindings,
    with_ledger,
    with_realtime,
)
from ._composition import hosted_composition, storage_lifecycle
from ._credentials import CEILING_SECONDS
from ._deployment import Deployment
from ._invited import InvitedPeople, LateHost, Served, caller_of
from ._signed import signed_person
from ._stage import check_execution, entitlement_source, stage, stage_tables
from ._stores import durable_audit, roster_pins, store_family, with_settings
from .identity import DatabricksIdentities

if TYPE_CHECKING:
    from batten.tether import AgentRuntime
    from tether.client.postgres import PostgresResources


def hostname_of(origin: str) -> str:
    """The host of the App's own origin, which must be exactly `https://<host>`."""
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or origin != f"https://{url.hostname}":
        raise ValueError("expected canonical Databricks Apps HTTPS origin")
    return url.hostname


@asynccontextmanager
async def draining(bindings: DatabricksBindings | None) -> AsyncGenerator[None, None]:
    """Open realtime streams end when the app stops, before the host drains."""
    try:
        yield
    finally:
        await end_streams(bindings)


def person_purposes(
    deployment: Deployment, bindings: DatabricksBindings | None
) -> frozenset[str]:
    """What the release uses a signed-in person's own token for (`_credentials.SCOPES`)."""
    if bindings is None:
        return frozenset()
    found: set[str] = set()
    if "governed_data" in deployment.settings and bindings.governed is not None:
        found.add("governed")
    stores = {} if bindings.storage is None else bindings.storage.resources
    if any(getattr(s, "credential_mode", None) == "person" for s in stores.values()):
        found.add("files")
    bound = {} if bindings.model is None else bindings.model.aliases
    if any(
        alias.id in bound and bound[alias.id].identity == "caller"
        for alias in parse_aliases(deployment.settings.get("model", {"aliases": []}))
    ):
        found.add("model")
    return frozenset(found)


async def end_streams(bindings: DatabricksBindings | None) -> None:
    if bindings is not None and bindings.realtime is not None:
        await bindings.realtime.broker.aclose()


@dataclass(frozen=True)
class Limits:
    """How much one host process does at once. The pools are database connections: the
    capability stores' and, when the stores binding names an agent schema, the agent store's.
    `token_seconds` is the longest a person's own token is held for one request, and
    `admission_seconds` how long an invited person's admissions are trusted before they are
    read again (SD-034 5.6)."""

    store_connections: int = 8
    agent_connections: int = 4
    max_concurrency: int = 4
    timeout_seconds: float = 30.0
    token_seconds: float = CEILING_SECONDS
    admission_seconds: float = 60.0


@dataclass(frozen=True)
class Running:
    """A started host. `live` is the operator's bindings with what the host built itself;
    `purposes` is what it uses a person's own token for. `runtime` serves the declared
    agents, with their sessions in `agents`."""

    host: Host
    log: LocalObservations
    root: Path
    live: DatabricksBindings | None
    family: StoreFamily | None
    agents: PostgresResources | None
    runtime: AgentRuntime | None
    capabilities: HostCapabilities | None
    purposes: frozenset[str]

    async def drain(self) -> None:
        """End every event stream and close the agents, which cancels a running turn."""
        await end_streams(self.live)
        if self.runtime is not None:
            await self.runtime.aclose()


def agent_routes(
    started: Running, identities: DatabricksIdentities, origin: str, path: str
) -> list[BaseRoute]:
    """The agent API under `path`, when the release declares agents."""
    if started.runtime is None or started.agents is None:
        return []
    return [
        agent_route(
            started.runtime,
            started.agents,
            identities,
            origin,
            path=path,
        )
    ]


def transfer_routes(started: Running, path: str) -> list[BaseRoute]:
    """The upload and download route at `path`, when the operator gave `transfers`: as the
    person the gate let in, with the pending tokens in the stores schema."""
    given = None if started.live is None else started.live.transfers
    if given is None or started.family is None or started.capabilities is None:
        return []

    def person(request: Request) -> Actor | None:
        return getattr(request.state, "actor", None)

    tokens = PostgresTransferTokens(started.family.source, started.family.scope)
    return [
        transfer_route(
            given,
            started.host,
            person,
            started.capabilities.stores.transfer,
            path=path,
            tokens=tokens,
        )
    ]


class Serving:
    """A checked deployment, ready to start. Construction refuses an unsound composition."""

    def __init__(
        self,
        deployment: Deployment,
        database: HostedConnection | str,
        audit: Path,
        identities: DatabricksIdentities,
        bindings: DatabricksBindings | None,
        ledger_key: bytes | None,
        authors: tuple[str, ...],
        limits: Limits,
        host_material: bytes | None = None,
        identity_key: str | None = None,
    ) -> None:
        if deployment.data.tables and host_material is None:
            raise ValueError("serving UMF tables needs the host material")
        if deployment.data.shared != (identity_key is not None):
            raise ValueError(
                "a shared table installation needs the identity key, and only it takes one"
            )
        self._material, self._identity_key = host_material, identity_key
        self.deployment, self.identities, self.limits = deployment, identities, limits
        self.bindings = effective_bindings(deployment, bindings, authors)
        check_bindings(deployment, self.bindings)
        check_agents(deployment, self.bindings)
        self._own = None if self.bindings is None else self.bindings.execution
        check_execution(deployment, self._own)
        if deployment.entitlements is not None and not identities.verifies_tokens:
            raise ValueError("entitlements need token verification to read groups")
        self._database, self._audit = database, audit
        self._keys = None if ledger_key is None else LedgerKeys(ledger_key)
        warn_refused(deployment.operation_names, deployment.grants)
        self._operations = deployment.operations

    def _staged(
        self, hosted: HostedConnection
    ) -> AbstractContextManager[tuple[Execution, Path]]:
        if self._material is not None and self.deployment.data.tables:
            shared = self._identity_key is not None
            return stage_tables(
                self.deployment,
                hosted,
                self.identities,
                self._material,
                self._own,
                added=None if shared else self.identities.admit_added,
                identity_key=self._identity_key,
                identify=signed_person(self.identities) if shared else None,
            )
        return stage(self.deployment, hosted, self.identities.effective_people)

    def _served(self, family: StoreFamily | None, log: LocalObservations) -> Served:
        """Who the people are for `context.invitations()` and `context.person()`; where the
        operator allows invitations, the door that admits invited people as well."""
        identities, plan = self.identities, self.deployment.invitations
        if plan is not None and plan.allowance is not None and family is not None:
            store = PostgresInvitations(family.source, self.deployment.artifact.id)
            window = self.limits.admission_seconds
            identities.invited = InvitedPeople(store, log, window, time.monotonic)

        def invited(subject: str) -> Mapping[str, Any] | None:
            door = identities.invited
            return None if door is None else door.held.entry(subject)

        return Served(caller_of(identities.effective_people), invited)

    def _joining(self, gate: LateHost) -> None:
        """Once the host exists, the invited door runs `joined` as the batch actor."""
        door, plan = self.identities.invited, self.deployment.invitations
        if door is None or plan is None:
            return
        joined = plan.declaration.joined
        door.runner = gate.runner(
            joined,
            self.identities.batch_actor(),
            self.deployment.job_seconds(joined),
        )

    @asynccontextmanager
    async def running(
        self, recording: Callable[[LocalObservations], None]
    ) -> AsyncGenerator[Running, None]:
        """Open the stores, build the capabilities, start the host and admit the release.
        `recording` gets the audit log as soon as there is one. Nothing here migrates."""
        deployment, limits = self.deployment, self.limits
        hosted = connected(self._database)
        with self._staged(hosted) as (provider, root):
            self._audit.mkdir(parents=True, exist_ok=True, mode=0o700)
            log = LocalObservations(
                self._audit, deployment.artifact.id, timeout_ms=30_000
            )
            recording(log)
            try:
                async with (
                    store_family(
                        deployment,
                        hosted.conninfo,
                        hosted.async_password,
                        limits.store_connections,
                    ) as family,
                    opened_agent_store(
                        deployment,
                        hosted,
                        limits.agent_connections,
                        None if self.bindings is None else self.bindings.agents,
                    ) as agents,
                ):
                    log.durable = durable_audit(deployment, family)
                    pins = await roster_pins(deployment, family)
                    if pins is not None and deployment.admitting:
                        self.identities.open_door(Door(pins, log))
                    if deployment.data.shared:
                        if family is None:
                            raise ValueError(
                                "a shared installation needs the stores binding"
                            )
                        seen = PostgresPeopleSeen(family.source, family.scope)
                        self.identities.first_admissions = FirstAdmissions(seen, log)
                    served = self._served(family, log)
                    live = with_settings(
                        with_realtime(
                            with_ledger(self.bindings, family, self._keys),
                            deployment,
                            family,
                            self.identities.effective_people,
                        ),
                        deployment,
                        family,
                    )
                    execution, gate, capabilities = await hosted_composition(
                        deployment,
                        live,
                        self.identities.credentials,
                        log,
                        provider,
                        family,
                        served,
                    )
                    host = create_host(
                        HostConfig(
                            deployment.artifact,
                            self._operations,
                            limits.max_concurrency,
                            limits.timeout_seconds,
                        ),
                        HostServices(self.identities, log, execution, "owned"),
                        entitlement_source(deployment, provider, self.identities),
                    )
                    gate.bind(host)
                    self._joining(gate)
                    async with storage_lifecycle(live), host:
                        if not await host.admit(deployment.artifact):
                            raise RuntimeError("hosted release admission refused")
                        async with (
                            draining(live),
                            opened_agents(
                                deployment,
                                live,
                                host,
                                self._operations,
                                log,
                                agents,
                                family,
                                capabilities,
                            ) as runtime,
                        ):
                            yield Running(
                                host,
                                log,
                                root,
                                live,
                                family,
                                agents,
                                runtime,
                                capabilities,
                                person_purposes(deployment, live),
                            )
            finally:
                self.identities.open_door(None)
                self.identities.first_admissions = None
                self.identities.invited = None
                await log.aclose()
