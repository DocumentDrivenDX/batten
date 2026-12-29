from __future__ import annotations

import shutil
import uuid
from collections.abc import Mapping
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

from batten.asgi import (
    create_app,
    create_registry,
    transfer_route,
)
from batten.capabilities import (
    BatchTablesBindingConfig,
    BrowserBindingConfig,
    JobsBindingConfig,
    RealtimeBindingConfig,
)
from batten.capabilities.compose import CapabilityBindings, compose
from batten.chromium import ChromiumConfig, build_browser_binding
from batten.contracts import (
    Actor,
    HostConfig,
    HostServices,
    InstalledPerson,
)
from batten.entitlements import EntitlementSource, parse_entitlements
from batten.hosting.invited import LateHost
from batten.jobs import StoreBackend
from batten.jobs.sqlite import SqliteStore
from batten.realtime import Audience, AudienceAccess, Broker, parse_channels
from batten.realtime.sse import audit_to, events_route
from batten.runtime import create_host
from batten.storage import StorageProvider
from batten.tables.batch import parse_batch_tables
from batten.umf_postgres.local import LocalTables, PreparedLocalInstall, initialize
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import BaseRoute

from ._agent_store import LocalAgentStore
from ._application import LocalApplication as LocalApplication
from ._application import LocalInvitations
from ._audiences import AUDIENCES_FILE, read_audiences, write_audiences
from ._closing import Closing
from ._cookie import CookieSource
from ._directory import people_directory
from ._graphql_guard import MIN_RESPONSE_BYTES
from ._graphql_route import graphql_routes
from ._installed import InstalledPeople
from ._invited import LocalPeople, local_invited
from ._jobs import HostExecutor, LocalJobs
from ._notify import build_notify
from ._observations import LocalObservations
from ._people import bind_people
from ._permissions import bind_permissions
from ._profile import CapabilityProfile, PermissionsProfile, load_profile
from ._seeds import refuse_person_seeds
from ._server import GRACE_SECONDS, Drain, ReadyServer
from ._settings import LocalSettings
from ._shared import SharedStore, signed
from .graphql import GraphqlExposure, GraphqlOperation

if TYPE_CHECKING:
    from tether.client.postgres import PostgresResources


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
        self.identities = LocalPeople(
            application.people,
            max_sessions=settings.max_sessions,
            ttl_seconds=settings.session_ttl_seconds,
            roles=application.roles,
            memberships=application.memberships,
        )
        self.cookies = CookieSource(self.identities)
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
        self._invited = local_invited(
            application, self.identities, self.tables, self.observations
        )
        self._shared = SharedStore(self.tables, application.artifact.id)
        self._ids = self.tables.candidate_ids({
            *self._inside(),
            *application.native_people,
        })
        self._installed = InstalledPeople()
        execution = application.execution(self.tables.provider, self._installed)
        gate = LateHost()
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
                invitations=self._invited.binding(gate),
                people=bind_people(self.identities, application.job_subject),
                batch_tables=BatchTablesBindingConfig(self.tables.batch),
                directory=people_directory(
                    self._inside(),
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
        job = application.job_subject
        self._invited.joining(
            gate,
            None if job is None else self.identities.service(job),
            settings.max_job_seconds or settings.timeout_seconds,
        )
        self.jobs = self._build_jobs()
        self._mounted: list[BaseRoute] = []
        self._drains: list[Drain] = []

    def _inside(self) -> dict[str, Mapping[str, object]]:
        outside = self.identities.outside
        return {s: e for s, e in self.application.people.items() if s not in outside}

    def _entitlements(self) -> EntitlementSource | None:
        settings, memberships = self._entitled, self.application.memberships
        if settings is None:
            return None
        return EntitlementSource(
            settings,
            lambda subjects, ids: self.tables.entitlement_rows(
                settings.grants, subjects, ids
            ),
            lambda actor: {g for g, m in memberships.items() if actor.subject in m},
            self.identities.permanent_id,
        )

    def mount(self, *routes: BaseRoute, drain: Drain | None = None) -> None:
        self._mounted.extend(routes)
        if drain is not None:
            self._drains.append(drain)

    def _browser_binding(self) -> BrowserBindingConfig | None:
        given = self.application.browser
        if isinstance(given, ChromiumConfig):
            return build_browser_binding(given)
        return given

    def _realtime_binding(self) -> RealtimeBindingConfig | None:
        given = self.application.realtime
        if given is not None or "realtime" not in self.application.capability_settings:
            self._broker = given.broker if given else None
            return given
        self._audiences = self._realtime_audiences()
        self._broker = Broker(
            AudienceAccess(self._audiences, self._inside().__contains__)
        )
        return RealtimeBindingConfig(self._broker)

    def _realtime_audiences(self) -> Mapping[str, Audience]:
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

    async def initialize(
        self, *, prepared: PreparedLocalInstall | None = None, shared: bool = False
    ) -> None:
        app = self.application
        if self._entitled is not None:
            refuse_person_seeds(app.model, self._entitled.grants)
        await initialize(
            self.settings.data,
            app.model,
            app.database,
            app.native_people,
            app.memberships,
            prepared=prepared,
            shared=shared,
        )
        if self._broker is not None and self._audiences is not None:
            write_audiences(self.settings.data / AUDIENCES_FILE, self._audiences)
        store = self._invited.store
        if self._agents is not None or store is not None or shared:
            try:
                if shared:
                    await self._shared.provision()
                if self._agents is not None:
                    await self.provision_agent_store()
                if store is not None:
                    await store.provision()
            except BaseException:
                shutil.rmtree(self.settings.data)
                raise

    async def provision_agent_store(self) -> None:
        if self._agents is None:
            raise ValueError("the application names no agent schema")
        await self._agents.provision()

    @property
    def agent_store(self) -> PostgresResources | None:
        return None if self._agents is None else self._agents.resources

    async def open(self) -> None:
        incident = uuid.uuid4().hex
        try:
            await self.observations.capture(
                Actor("system"), "startup", incident, "started", False
            )
            async with self.observations.scope(Actor("system"), "startup", incident):
                await self.tables.open(signed(self.identities))
                if self._entitled is not None:
                    await self.tables.entitlement_rows(self._entitled.grants, (), ())
                    await self.tables.refuse_malformed_persons(self._entitled.grants)
            await self._open_people()
            if self._agents is not None:
                await self._agents.open()
            if self._invited.store is not None:
                await self._invited.store.open()
            await self.observations.capture(
                Actor("system"), "startup", incident, "succeeded", False
            )
            for provider in self._storage_providers():
                await provider.prepare()
            if self.jobs is not None:
                await self.jobs.start()
        except BaseException:
            await self._close_storage()
            if self._invited.store is not None:
                await self._invited.store.aclose()
            if self._agents is not None:
                await self._agents.aclose()
            await self._shared.aclose()
            await self.tables.aclose()
            await self.observations.aclose()
            raise

    async def _open_people(self) -> None:
        ids = self.tables.permanent_ids(self._ids, self._ids)
        if any(ids[subject] != found for subject, found in self._ids.items()):
            raise ValueError(
                "the installed person ids changed since the host was built"
            )
        self.identities.ids = ids
        if self.tables.shared:
            await self._shared.open(self.identities, self.observations)
            return
        roles = {
            role: subject for subject, role in self.application.native_people.items()
        }
        if self.tables.subjects != roles:
            raise ValueError("installed native identity profile changed")
        self._installed.fill({
            role: InstalledPerson(ids[subject], subject)
            for role, subject in roles.items()
        })

    def person_id(self, login: str) -> str | None:
        return self.identities.ids.get(login)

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
            *self._invited.routes(self.host, self.cookies),
            *graphql_routes(
                self.host,
                self.cookies,
                self.application.graphql,
                self.settings.max_body_bytes,
            ),
            *self._mounted,
        )

    def _transfer_routes(self) -> tuple[BaseRoute, ...]:
        given, stores = self.application.transfers, self.capabilities.stores.transfer
        if given is None:
            return ()

        def person(request: Request) -> Actor | None:
            return self.cookies.actor(request)

        return (transfer_route(given, self.host, person, stores),)

    def _realtime_routes(self) -> tuple[BaseRoute, ...]:
        if self._broker is None:
            return ()
        return (
            events_route(
                self._broker,
                self.cookies.actor,
                keepalive=self.application.realtime_keepalive,
                audit=audit_to(self.observations),
                person=self.identities.permanent_id,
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
        async with AsyncExitStack() as ends:
            for drain in reversed(self._drains):
                ends.push_async_callback(drain)
            if self._broker is not None:
                await self._broker.aclose()

    async def aclose(self) -> None:
        jobs = () if self.jobs is None else (self.jobs.aclose,)
        agents = () if self._agents is None else (self._agents.aclose,)
        store = self._invited.store
        invited = () if store is None else (store.aclose,)
        storage = (provider.aclose for provider in self._storage_providers())
        with Closing() as closing:
            await closing.always(self.drain)
            await closing.run(*jobs)
            report = await self.host.aclose()
            if report.state != "closed":
                raise RuntimeError("local host still draining; resources retained")
            await closing.run(*storage, *agents, *invited, self._shared.aclose)
            await closing.run(self.tables.aclose, self.observations.aclose)


__all__ = [
    "CapabilityProfile",
    "GraphqlExposure",
    "GraphqlOperation",
    "HostExecutor",
    "LocalApplication",
    "LocalInvitations",
    "LocalRuntime",
    "LocalSettings",
    "PermissionsProfile",
    "bind_permissions",
    "build_notify",
    "load_profile",
]
