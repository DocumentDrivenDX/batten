"""Explicit local composition; optional provider dependencies stay out of core."""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from batten.asgi import (
    AppListing,
    LocalIdentities,
    Transfers,
    create_app,
    create_registry,
    transfer_route,
)
from batten.capabilities import (
    BatchTablesBindingConfig,
    BrowserBindingConfig,
    EgressBinding,
    GovernedBindingConfig,
    GraphBindingConfig,
    Hook,
    JobsBindingConfig,
    MessagingBindingConfig,
    ModelBindingConfig,
    NotifyBindingConfig,
    OntologyBindingConfig,
    PermissionBindingConfig,
    PlatformBindingConfig,
    RealtimeBindingConfig,
    SecretsBinding,
    ServicesBindingConfig,
    StorageBindingConfig,
    VectorBindingConfig,
)
from batten.capabilities.compose import CapabilityBindings, LateGate, compose
from batten.chromium import ChromiumConfig, build_browser_binding
from batten.contracts import (
    Actor,
    ArtifactRef,
    Execution,
    HostConfig,
    HostServices,
    Operation,
)
from batten.entitlements import EntitlementSource, parse_entitlements
from batten.jobs import StoreBackend
from batten.jobs.sqlite import SqliteStore
from batten.realtime import Audience, AudienceAccess, Broker, parse_channels
from batten.realtime.sse import audit_to, events_route
from batten.runtime import create_host
from batten.storage import StorageProvider
from batten.tables import TablePort
from batten.tables.batch import parse_batch_tables
from batten.umf_postgres.local import LocalTables, PreparedLocalInstall, initialize
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import BaseRoute

from ._agent_store import LocalAgentStore
from ._audiences import AUDIENCES_FILE, read_audiences, write_audiences
from ._closing import Closing
from ._directory import people_directory
from ._graphql_guard import MIN_RESPONSE_BYTES
from ._graphql_route import graphql_routes
from ._jobs import LocalJobs
from ._notify import BuiltNotify, build_notify
from ._observations import LocalObservations
from ._people import bind_people
from ._permissions import bind_permissions
from ._profile import CapabilityProfile, PermissionsProfile, load_profile
from ._server import GRACE_SECONDS, Drain, ReadyServer
from ._settings import LocalSettings
from .graphql import GraphqlExposure, GraphqlOperation

if TYPE_CHECKING:
    from tether.client import ClientLimits
    from tether.client.postgres import PostgresResources


@dataclass(frozen=True)
class LocalApplication:
    listing: AppListing
    artifact: ArtifactRef
    model: Path
    assets: Path
    operations: tuple[Operation, ...]
    people: Mapping[str, Mapping[str, object]]
    native_people: dict[str, str]
    memberships: dict[str, list[str]]
    database: dict[str, object]
    execution: Callable[[TablePort, Mapping[str, str]], Execution]
    capability_settings: Mapping[str, object] = field(default_factory=dict)
    secrets: SecretsBinding | None = None
    egress: EgressBinding | None = None
    ontology: OntologyBindingConfig | None = None
    notify: NotifyBindingConfig | None = None
    graph: GraphBindingConfig | None = None
    realtime: RealtimeBindingConfig | None = None
    realtime_audiences: Mapping[str, Audience] | None = None
    realtime_keepalive: float = 15.0
    governed: GovernedBindingConfig | None = None
    models: ModelBindingConfig | None = None
    vectors: VectorBindingConfig | None = None
    messaging: MessagingBindingConfig | None = None
    platform: PlatformBindingConfig | None = None
    services: ServicesBindingConfig | None = None
    permissions: PermissionBindingConfig | None = None
    browser: BrowserBindingConfig | ChromiumConfig | None = None
    storage: StorageBindingConfig | None = None
    hooks: Mapping[str, Hook] = field(default_factory=dict)
    job_subject: str | None = None
    job_interval_seconds: float = 15.0
    graphql: GraphqlExposure | None = None
    transfers: Transfers | None = None
    entitlements: Mapping[str, object] | None = None
    agent_schema: str | None = None
    agent_client_limits: ClientLimits | None = None
    roles: frozenset[str] = frozenset()  # what `people` entries may name


class LocalRuntime:
    def __init__(self, application: LocalApplication, settings: LocalSettings):
        if (
            application.graphql is not None
            and settings.max_body_bytes < MIN_RESPONSE_BYTES
        ):
            raise ValueError(
                f"configured response limit below {MIN_RESPONSE_BYTES} bytes"
            )
        self.application, self.settings = application, settings
        self._audiences: Mapping[str, Audience] | None = None
        self._job_store: SqliteStore | None = None
        self._entitled = (
            None
            if application.entitlements is None
            else parse_entitlements(application.entitlements)
        )
        self.identities = LocalIdentities(
            application.people,
            max_sessions=settings.max_sessions,
            ttl_seconds=settings.session_ttl_seconds,
            roles=application.roles,
        )
        self.observations = LocalObservations(
            settings.data,
            application.artifact.id,
            timeout_ms=int(settings.timeout_seconds * 1000),
        )
        declared = application.capability_settings.get("batch_tables")
        batch = None if declared is None else parse_batch_tables(declared)
        self.tables = LocalTables(
            settings.data,
            application.model,
            self.identities,
            self.observations.provider,
            batch,
            entitlements=self._entitled is not None,
        )
        self._agents = (
            None
            if application.agent_schema is None
            else LocalAgentStore(
                self.tables,
                application.agent_schema,
                application.database["schema"],
                application.agent_client_limits,
            )
        )
        subjects = {r: s for s, r in application.native_people.items()}
        execution = application.execution(self.tables.provider, subjects)
        gate = LateGate()
        # Refuses construction when declared secrets or connections cannot be admitted.
        composed = compose(
            gate,
            self.observations,
            application.capability_settings,
            CapabilityBindings(
                secrets=application.secrets,
                egress=application.egress,
                ontology=application.ontology,
                jobs=self._jobs_binding(),
                notify=application.notify,
                graph=application.graph,
                realtime=self._realtime_binding(),
                governed=application.governed,
                model=application.models,
                vector=application.vectors,
                messaging=application.messaging,
                platform=application.platform,
                services=application.services,
                permissions=application.permissions,
                browser=self._browser_binding(),
                storage=application.storage,
                people=bind_people(self.identities, application.job_subject),
                batch_tables=BatchTablesBindingConfig(self.tables.batch),
                directory=people_directory(
                    application.people,
                    application.memberships,
                    application.job_subject,
                    self.identities.revoked,
                ),
            ),
            execution,
            application.hooks,
            {operation.id for operation in application.operations},
        )
        self.capabilities, execution = composed.capabilities, composed.execution
        pins = (
            {"read.consistency": "request-snapshot-1"}
            if application.graphql is not None
            else {}
        )
        self.host = create_host(
            HostConfig(
                application.artifact,
                application.operations,
                settings.max_concurrency,
                settings.timeout_seconds,
                pins,
                settings.max_operation_seconds,
                settings.max_job_seconds,
            ),
            HostServices(self.identities, self.observations, execution, "owned"),
            self._entitlements(),
        )
        gate.bind(self.host)
        self.jobs = self._build_jobs()
        self._mounted: list[BaseRoute] = []
        self._drains: list[Drain] = []

    def _entitlements(self) -> EntitlementSource | None:
        """The declared entitlements, with rows from the application's own tables and the
        groups the application was given for its people (`memberships`)."""
        settings, memberships = self._entitled, self.application.memberships
        if settings is None:
            return None
        return EntitlementSource(
            settings,
            lambda subjects, ids: self.tables.entitlement_rows(
                settings.grants, subjects, ids
            ),
            lambda actor: {g for g, m in memberships.items() if actor.subject in m},
        )

    def mount(self, *routes: BaseRoute, drain: Drain | None = None) -> None:
        """Add routes to the application's app before it is built, for example the agent API
        a `batten.tether.AgentRuntime` serves (`mount_api`). The caller owns their lifetime.
        `drain`, safe to call twice, ends their event streams before the host waits for open
        connections: for an agent API, the runtime's `aclose`, which cancels its turns."""
        self._mounted.extend(routes)
        if drain is not None:
            self._drains.append(drain)

    def _browser_binding(self) -> BrowserBindingConfig | None:
        """Chromium configuration is verified against its pin and attested here, so the host
        refuses to start when a source's strings differ from what the provider computed."""
        given = self.application.browser
        if isinstance(given, ChromiumConfig):
            return build_browser_binding(given)
        return given

    def _realtime_binding(self) -> RealtimeBindingConfig | None:
        """Declared channels get a broker that serves the people in each channel's audience."""
        given = self.application.realtime
        if given is not None or "realtime" not in self.application.capability_settings:
            self._broker = given.broker if given else None
            return given
        people = self.application.people
        self._audiences = self._realtime_audiences()
        self._broker = Broker(AudienceAccess(self._audiences, people.__contains__))
        return RealtimeBindingConfig(self._broker)

    def _realtime_audiences(self) -> Mapping[str, Audience]:
        """The audiences the application was given, else the file `initialize` wrote, else
        everyone for each declared application channel (what `initialize` writes)."""
        if self.application.realtime_audiences is not None:
            return self.application.realtime_audiences
        path = self.settings.data / AUDIENCES_FILE
        if path.is_file():
            return read_audiences(path)
        settings = self.application.capability_settings["realtime"]
        channels = parse_channels(
            settings["channels"] if isinstance(settings, Mapping) else None
        )
        return {c.id: "everyone" for c in channels if c.scope == "application"}

    def _jobs_binding(self) -> JobsBindingConfig | None:
        """Declared jobs or schedules need a service identity; the store is created lazily."""
        settings = self.application.capability_settings
        if not (settings.get("jobs") or settings.get("schedules")):
            return None
        subject = self.application.job_subject
        if subject is None or subject not in self.application.people:
            raise ValueError("jobs need job_subject naming a declared person")
        self._job_store = SqliteStore(self.settings.data / "jobs.sqlite3")
        return JobsBindingConfig(StoreBackend(self._job_store))

    def _build_jobs(self) -> LocalJobs | None:
        subject = self.application.job_subject
        if self._job_store is None or subject is None:
            return None
        return LocalJobs(
            self._job_store,
            self.host,
            self.identities,
            subject,
            self.capabilities.job_specs,
            self.capabilities.schedule_specs,
            self.application.job_interval_seconds,
            self.capabilities.permissions.job_access,
        )

    async def initialize(self, *, prepared: PreparedLocalInstall | None = None) -> None:
        app = self.application
        await initialize(
            self.settings.data,
            app.model,
            app.database,
            app.native_people,
            app.memberships,
            prepared=prepared,
        )
        if self._broker is not None and self._audiences is not None:
            write_audiences(self.settings.data / AUDIENCES_FILE, self._audiences)
        if self._agents is not None:
            try:
                await self.provision_agent_store()
            except BaseException:
                shutil.rmtree(self.settings.data)  # made just now; init can run again
                raise

    async def provision_agent_store(self) -> None:
        """Create or upgrade the schema `LocalApplication.agent_schema` names, before `open`.
        `initialize` does it for a new data directory. Running it again changes nothing."""
        if self._agents is None:
            raise ValueError("the application names no agent schema")
        await self._agents.provision()

    @property
    def agent_store(self) -> PostgresResources | None:
        """The open agent store, or None without an agent schema. Pass its `storage` to the agent
        runtime and the store to `batten.tether.mount_api`, which recovers a killed host's turns."""
        return None if self._agents is None else self._agents.resources

    async def open(self) -> None:
        incident = uuid.uuid4().hex
        try:
            await self.observations.capture(
                Actor("system"), "startup", incident, "started", False
            )
            async with self.observations.scope(Actor("system"), "startup", incident):
                await self.tables.open()
                if self._entitled is not None:
                    # A record that cannot be read stops the start.
                    await self.tables.entitlement_rows(self._entitled.grants, (), ())
            if self.tables.subjects != {
                role: subject
                for subject, role in self.application.native_people.items()
            }:
                raise ValueError("installed native identity profile changed")
            if self._agents is not None:
                await self._agents.open()
            await self.observations.capture(
                Actor("system"), "startup", incident, "succeeded", False
            )
            for provider in self._storage_providers():
                await provider.prepare()
            if self.jobs is not None:
                await self.jobs.start()
        except BaseException:
            await self._close_storage()
            if self._agents is not None:
                await self._agents.aclose()
            await self.tables.aclose()
            await self.observations.aclose()
            raise

    def _storage_providers(self) -> tuple[StorageProvider, ...]:
        binding = self.application.storage
        return () if binding is None else tuple(binding.resources.values())

    async def _close_storage(self) -> None:
        for provider in self._storage_providers():
            await provider.aclose()

    def app(self) -> Starlette:
        return create_app(
            self.host,
            self.identities,
            self.application.assets,
            origin=f"http://127.0.0.1:{self.settings.port}",
            max_body_bytes=self.settings.max_body_bytes,
            additional_routes=self._app_routes(),
            scoped=bool(self.application.hooks),
        )

    def _app_routes(self) -> tuple[BaseRoute, ...]:
        return (
            *self._realtime_routes(),
            *self._transfer_routes(),
            *graphql_routes(
                self.host,
                self.identities,
                self.application.graphql,
                self.settings.max_body_bytes,
            ),
            *self._mounted,  # last: a mount under /api must not shadow the routes above
        )

    def _transfer_routes(self) -> tuple[BaseRoute, ...]:
        given, stores = self.application.transfers, self.capabilities.stores.transfer
        if given is None:
            return ()

        def person(request: Request) -> Actor | None:
            return self.identities.resolve(request.cookies.get("batten_local"))

        return (transfer_route(given, self.host, person, stores),)

    def _realtime_routes(self) -> tuple[BaseRoute, ...]:
        if self._broker is None:
            return ()
        identities = self.identities
        return (
            events_route(
                self._broker,
                lambda request: identities.resolve(request.cookies.get("batten_local")),
                keepalive=self.application.realtime_keepalive,
                audit=audit_to(self.observations),
            ),
        )

    def asgi(self) -> Starlette:
        return create_registry(
            ((self.application.listing, self.app()),),
            origin=f"http://127.0.0.1:{self.settings.port}",
        )

    async def serve(self) -> None:
        import uvicorn

        server = ReadyServer(
            uvicorn.Config(
                self.asgi(),
                host="127.0.0.1",
                port=self.settings.port,
                proxy_headers=False,
                access_log=False,
                log_level="warning",
                timeout_graceful_shutdown=GRACE_SECONDS,
            ),
            self.drain,
        )
        await server.serve()

    async def drain(self) -> None:
        """End the realtime streams, then what each mount gave as its `drain`. Each one runs,
        also when another has failed."""
        async with AsyncExitStack() as ends:
            for drain in reversed(self._drains):
                ends.push_async_callback(drain)
            if self._broker is not None:
                await self._broker.aclose()

    async def aclose(self) -> None:
        """Close everything, then raise the first error. It carries a note for each later one.
        A cancel during the drain is raised after the rest is closed, and one later at once."""
        jobs = () if self.jobs is None else (self.jobs.aclose,)
        agents = () if self._agents is None else (self._agents.aclose,)
        storage = (provider.aclose for provider in self._storage_providers())
        with Closing() as closing:
            await closing.always(self.drain)  # streams end before the host drains
            await closing.run(*jobs)
            report = await self.host.aclose()
            if report.state != "closed":
                raise RuntimeError("local host still draining; resources retained")
            await closing.run(*storage, *agents)
            await closing.run(self.tables.aclose, self.observations.aclose)


__all__ = [
    "BuiltNotify",
    "CapabilityProfile",
    "GraphqlExposure",
    "GraphqlOperation",
    "LocalApplication",
    "LocalRuntime",
    "LocalSettings",
    "PermissionsProfile",
    "bind_permissions",
    "build_notify",
    "load_profile",
]
