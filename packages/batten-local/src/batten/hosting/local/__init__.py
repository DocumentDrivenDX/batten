"""Explicit local composition; optional provider dependencies stay out of core."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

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
from starlette.routing import BaseRoute

from ._graphql_guard import MIN_RESPONSE_BYTES
from ._graphql_route import graphql_routes
from ._jobs import LocalJobs
from ._notify import BuiltNotify, build_notify
from ._observations import LocalObservations
from ._people import bind_people
from ._permissions import bind_permissions
from ._profile import CapabilityProfile, PermissionsProfile, load_profile
from ._server import ReadyServer
from .graphql import GraphqlExposure, GraphqlOperation

AUDIENCES_FILE = "realtime-audiences.json"


def read_audiences(path: Path) -> dict[str, Audience]:
    """`{"audiences": {"<channel>": "everyone" | ["<subject>", ...]}}`; errors name no values."""
    document = json.loads(path.read_text(encoding="utf-8"))
    found = document.get("audiences") if isinstance(document, dict) else None
    if not isinstance(found, dict) or set(document) != {"audiences"}:
        raise ValueError("realtime audiences file must hold only an audiences object")
    audiences: dict[str, Audience] = {}
    for channel, who in found.items():
        if who == "everyone":
            audiences[str(channel)] = "everyone"
        elif isinstance(who, list) and all(isinstance(s, str) for s in who):
            audiences[str(channel)] = frozenset(who)
        else:
            raise ValueError(f"realtime audience of {channel} is not valid")
    return audiences


def write_audiences(path: Path, audiences: Mapping[str, Audience]) -> None:
    shown = {
        channel: who if who == "everyone" else sorted(who)
        for channel, who in audiences.items()
    }
    path.write_text(json.dumps({"audiences": shown}, indent=2) + "\n", encoding="utf-8")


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
    roles: frozenset[str] = frozenset()  # what `people` entries may name


@dataclass(frozen=True)
class LocalSettings:
    data: Path
    port: int
    max_concurrency: int
    timeout_seconds: float
    max_body_bytes: int
    max_sessions: int
    session_ttl_seconds: float
    max_operation_seconds: float | None = None
    max_job_seconds: float | None = None

    def __post_init__(self) -> None:
        if any(
            type(value) is not int
            for value in (
                self.port,
                self.max_concurrency,
                self.max_body_bytes,
                self.max_sessions,
            )
        ):
            raise ValueError("integer local limits required")
        if any(
            type(value) not in (int, float) or not math.isfinite(value)
            for value in (self.timeout_seconds, self.session_ttl_seconds)
        ):
            raise ValueError("finite local deadlines required")
        if not self.data.is_absolute() or not 1024 <= self.port <= 65535:
            raise ValueError("absolute local data path and unprivileged port required")
        if (
            min(
                self.max_concurrency,
                self.timeout_seconds,
                self.max_body_bytes,
                self.max_sessions,
                self.session_ttl_seconds,
            )
            <= 0
        ):
            raise ValueError("explicit positive local limits required")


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
        subjects = {
            role: subject for subject, role in application.native_people.items()
        }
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
            lambda actor: {
                g for g, held in memberships.items() if actor.subject in held
            },
        )

    def mount(self, *routes: BaseRoute) -> None:
        """Add routes to the application's app before it is built, for example the agent API
        a `batten.tether.AgentRuntime` serves (`mount_api`). The caller owns their lifetime."""
        self._mounted.extend(routes)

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
            await self.observations.capture(
                Actor("system"), "startup", incident, "succeeded", False
            )
            for provider in self._storage_providers():
                await provider.prepare()
            if self.jobs is not None:
                await self.jobs.start()
        except BaseException:
            await self._close_storage()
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
        given = self.application.transfers
        if given is None:
            return ()
        stores = self.capabilities.context
        return (transfer_route(given, self.host, self.identities, stores),)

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
            ),
            None if self._broker is None else self._broker.aclose,
        )
        await server.serve()

    async def aclose(self) -> None:
        if self._broker is not None:
            await self._broker.aclose()  # open streams end before the host drains
        if self.jobs is not None:
            await self.jobs.aclose()
        report = await self.host.aclose()
        if report.state != "closed":
            raise RuntimeError("local host still draining; resources retained")
        await self._close_storage()
        await self.tables.aclose()
        await self.observations.aclose()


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
