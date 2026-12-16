"""One Tether client host per batten application (CONTRACT-033 composition).

The host builds it from the application's `agents` settings, its declared operations and the
existing `ModelBindingConfig`; no new model configuration type is added."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Self, cast

from batten.agent import AgentDeclaration, check_agents, parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor as HostActor
from batten.contracts import Operation
from batten.model import AliasSpec
from pydantic import JsonValue

from tether.client import Actor as TetherActor
from tether.client import (
    AgentSpec,
    AuthzRequest,
    ClientHost,
    ClientLimits,
    ClientPorts,
    ClientProtocol,
    ClientSettings,
    ContextConfig,
    ExecutionDenied,
    ExecutionLimits,
    ModelExecutionLimits,
    ProvidedStorage,
    SessionStore,
    TelemetryLimits,
    TokenEstimator,
    UnknownSession,
    VolatileSettings,
)

from ._audit import ObservationsAudit
from ._entitlements import EntitledHost, SessionEntitlements
from ._identity import Token, tether_actor
from ._model import AliasModel, Capture
from ._policy import Authorize, BattenPolicy, Guard, SessionActors
from ._provider import BattenProvider
from ._session import Held, HeldScopes, SessionClient, checked
from ._span import Attributes
from ._states import Fact, States, state_digest
from ._store import STORE_ACTOR, TURN_ENTRIES, turn_entries
from ._tools import operation_tools

LOOKUP_ENTRIES = (100, 10_000)
"""The first fits a turn with one tool call. The second is as many changes as Tether keeps
for a follower to replay."""
VOLATILE_ENTRIES = 1_000
"""What Tether's process-only store reads, which nothing can raise."""
LOST = ("undelivered", "dropped_full", "dropped_bytes", "failed")
"""Tether's counts of audit records that were not written: given up on, refused by a full queue,
too large, and refused by the host's own capture. Tether writes a record after the step it
describes, so a failed write fails no call and only these counts show it. A write that Tether
cancelled is in both `undelivered` and `failed`."""


@dataclass(frozen=True)
class AgentBindingConfig:
    """Operator configuration for the Tether client host.

    `storage` is Tether's PostgreSQL store (`tether.client.postgres.PostgresResources`
    `.storage`) in its own schema, migrated by a provisioning identity, never here (ADR-021).
    None is Tether's process-only store, for tests and a host that declares itself
    single-process and volatile. `context` holds Tether's model limits per alias.
    `settle_timeout_seconds` is how much longer than `client_limits.shutdown_timeout_seconds`
    a close waits for turns that are slow to stop.

    `client_limits.max_lookup_entries` is how many stored entries one turn may have for its
    result to be read, from 100 to 10,000: 2,000 when not set, or 1,000 with the process-only
    store, which reads no more. Give `agent_store` the same `client_limits`."""

    context: ContextConfig
    estimator: TokenEstimator
    client_limits: ClientLimits
    model_limits: ModelExecutionLimits
    storage: ProvidedStorage | None = None
    execution_limits: ExecutionLimits | None = None
    fact_timeout_seconds: float = 2.0
    settle_timeout_seconds: float = 5.0

    def __post_init__(self) -> None:
        low, high = LOOKUP_ENTRIES
        if not low <= self.client_limits.max_lookup_entries <= high:
            raise ValueError(
                f"client_limits.max_lookup_entries must be from {low} to {high}"
            )


async def _check_store(store: SessionStore, entries: int) -> None:
    """Refuse a store that cannot read as many entries as the clients ask of it, which would
    fail every turn."""
    try:
        await store.for_actor(STORE_ACTOR).lookup(
            "none", STORE_ACTOR.id, kind="key", value="none", limit=entries
        )
    except UnknownSession:
        return
    except ValueError:
        raise ValueError(
            f"client_limits.max_lookup_entries is {entries}, more than the agent store reads"
        ) from None


def agent_spec(agent: AgentDeclaration) -> AgentSpec:
    ext: dict[str, JsonValue] = json.loads(json.dumps(dict(agent.ext)))
    if agent.states:
        ext["batten.states"] = state_digest(agent.states)
    return AgentSpec(
        id=agent.id,
        version=agent.version,
        title=agent.title,
        instructions=agent.instructions,
        model=agent.alias,
        tools=tuple(t.name for t in agent.tools),
        max_steps=agent.max_steps,
        ext=ext,
    )


class AgentRuntime:
    """Owns the Tether client host; `client(actor)` is the only way in.

    `aliases` are the application's declared model aliases (their output caps bound every
    agent request) and `guard` the ledger check, both required: a host with no ledger passes
    `declared_grants(agents, aliases)`."""

    def __init__(
        self,
        host: ClientHost,
        agents: tuple[AgentDeclaration, ...],
        policy: BattenPolicy,
        scopes: HeldScopes,
        capture: Capture,
        timeout_seconds: float,
        settle_seconds: float,
    ) -> None:
        self._host, self.agents = host, agents
        self._policy, self._scopes, self._capture = policy, scopes, capture
        self._timeout, self._settle = timeout_seconds, settle_seconds
        self._loss_reported = False

    @classmethod
    async def open(
        cls,
        *,
        host: EntitledHost,
        application: str,
        operations: Sequence[Operation],
        settings: object,
        model: ModelBindingConfig,
        aliases: Sequence[AliasSpec],
        capture: Capture,
        binding: AgentBindingConfig,
        guard: Guard,
        facts: Mapping[str, Fact] | None = None,
        authorize: Authorize | None = None,
        attributes: Attributes | None = None,
    ) -> Self:
        agents = parse_agents(settings)
        if not agents:
            raise ValueError("no agents declared")
        facts = dict(facts or {})
        declared = {a.id for a in aliases} & set(model.aliases)
        check_agents(agents, tuple(operations), declared, set(facts))
        actors, declared = SessionActors(), host.entitlements
        entitlements = (
            None if declared is None else SessionEntitlements(declared, operations)
        )
        states = States(host, tuple(operations), facts, binding.fact_timeout_seconds)
        provider = BattenProvider(
            agents,
            actors=actors,
            states=states,
            capture=capture,
            guard=guard,
            authorize=authorize,
            entitlements=entitlements,
        )
        scopes = HeldScopes()
        policy = BattenPolicy(actors, guard, authorize, scopes, entitlements, capture)
        storage = binding.storage if binding.storage is not None else VolatileSettings()
        default = VOLATILE_ENTRIES if binding.storage is None else TURN_ENTRIES
        entries = turn_entries(binding.client_limits, default)
        client_limits = binding.client_limits.model_copy(
            update={"max_lookup_entries": entries}
        )
        settings_ = ClientSettings(
            model=AliasModel(
                model,
                aliases,
                capture,
                guard,
                attributes,
                binding.fact_timeout_seconds,
            ),
            storage=storage,
            policy=policy,
            client_limits=client_limits,
            model_limits=binding.model_limits,
            context_config=binding.context,
            estimator=binding.estimator,
            specs=tuple(agent_spec(a) for a in agents),
            tools=operation_tools(agents, tuple(operations), host, application),
            identity_mode="caller",  # the alias binding decides what is sent (AliasModel)
            resume="off",
            default_spec=agents[0].id,
        )
        # Tether cancels an audit write after its limit, one second by default. A write to a
        # database can take longer.
        seconds = max(1.0, client_limits.shutdown_timeout_seconds)
        ports = ClientPorts(
            providers=(provider,),
            audit=ObservationsAudit(capture),
            execution_limits=binding.execution_limits,
            telemetry_limits=TelemetryLimits(
                delivery_timeout_seconds=seconds, shutdown_timeout_seconds=seconds
            ),
        )
        opened = await ClientHost.from_ports(settings_, ports=ports)
        try:
            await _check_store(opened.store, entries)
        except BaseException:
            await opened.aclose()
            raise
        scopes.store = opened.store
        timeout = binding.client_limits.read_timeout_seconds
        return cls(
            opened,
            agents,
            policy,
            scopes,
            capture,
            timeout,
            binding.settle_timeout_seconds,
        )

    async def start_session(
        self,
        actor: HostActor,
        agent: str,
        held: Mapping[str, Sequence[str]],
        *,
        ref: str | None = None,
        title: str | None = None,
    ) -> str:
        """Start a session about the resources in `held` (ids by kind) and return its id. Only
        the host can do this, only here, and the scope never changes afterwards: an application
        calls it from its own code, with ids it resolved itself. The application's `authorize`
        hook is asked first with `held` and no session id, then about the session itself. A
        `ref` the person already used returns that session if it has the same agent and scope,
        and is refused otherwise."""
        if agent not in {a.id for a in self.agents}:
            raise ValueError("unknown agent")
        scope, owner = checked(held), tether_actor(actor)
        async with asyncio.timeout(self._timeout):
            await self._readable(owner, f"owner:{owner.id}", scope)
            session_id = await self._scopes.create(owner, agent, scope, ref, title)
            await self._readable(owner, session_id, scope)
            await self._capture.capture(
                actor, f"agent:session:{agent}", session_id, "session_started", False
            )
        return session_id

    async def _readable(self, actor: TetherActor, resource: str, held: Held) -> None:
        decision = await self._policy.authorize(
            AuthzRequest(
                actor=actor, action="read_session", resource=resource, held=held
            )
        )
        if not decision.allowed:
            raise ExecutionDenied(decision.reason)

    def clients(self, actor: TetherActor) -> ClientProtocol:
        """`tether.client.ClientProvider` for the mounted web API."""
        return cast(ClientProtocol, SessionClient(self._host.client(actor)))

    def client(
        self,
        actor: HostActor,
        *,
        roles: frozenset[str] = frozenset(),
        token: Token | None = None,
    ) -> ClientProtocol:
        return self.clients(tether_actor(actor, roles=roles, token=token))

    async def aclose(self) -> None:
        """Cancel the running turns and wait until each is recorded, so that the caller may
        then close the store and the observations. Raises RuntimeError when they have not
        settled in time; those two are then still in use. A later call waits again.

        Also raises, once, when an audit record of Tether's was lost while this was open, with
        `LOST`'s counts. Nothing is in use then, and a later call returns. A caller that closes
        the host next does so in a `finally`, whichever error this raises."""
        if not await self._host.aclose():
            # Tether's own limit passed, and its cleanup goes on in the background, or it lost
            # audit records, which `wait_closed` does not report.
            settled = False
            with suppress(TimeoutError):
                async with asyncio.timeout(self._settle):
                    settled = await self._host.wait_closed()
            if not settled:
                raise RuntimeError(
                    "agent turns still ending; their resources are in use"
                )
        stats = self._host.audit_stats
        lost = {name: getattr(stats, name) for name in LOST}
        if any(lost.values()) and not self._loss_reported:
            self._loss_reported = True
            counts = " ".join(f"{name}={count}" for name, count in lost.items())
            raise RuntimeError(f"agent audit records were lost: {counts}")
