from __future__ import annotations

import os
import sys
import uuid
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from batten.asgi import OptionsAnswer, cors_from_environment
from batten.capabilities import InvocationContext
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.postgres.audit import PostgresAudit
from batten.umf_postgres.hosted import HostedConnection
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route, Router
from starlette.types import ASGIApp, Receive, Scope, Send

from ._agent_operator import AgentOperator
from ._capabilities import DatabricksBindings
from ._deployment import EMBEDDED, Deployment
from ._environment import (
    admit,
    audit_from_environment,
    identity_key_from_environment,
    key_from_environment,
    material_from_environment,
    origin_from_environment,
    token_seconds_from_environment,
    verifier_from_environment,
)
from ._gate import NO_STORE, RequestGate
from ._job_command import job_command
from ._model_serving import serving_alias
from ._platforms import Platform, process_platform
from ._realtime import realtime_route
from ._relational import ConnectionBudget, connection_for
from ._routes import (
    call_in_scope,
    credentials_reply,
    operation_reply,
    session_reply,
)
from ._server import serve
from ._serving import (
    Limits,
    Running,
    Serving,
    agent_routes,
    hostname_of,
    transfer_routes,
)
from ._unreached import run_command
from .identity import DatabricksIdentities, TokenVerifier

if TYPE_CHECKING:
    from tether.client.postgres import PostgresResources

UNAVAILABLE = {"status": "unavailable", "code": "unavailable"}
PROBE = "/readyz"
SIGN_IN = "/_batten/sign-in/"


@dataclass(frozen=True)
class Readiness:
    ready: bool
    host: str
    audit: str
    tables: str
    agent_store: str
    identity: str


class _Front:
    def __init__(
        self,
        app: ASGIApp,
        owner: EmbeddedHost,
        gate: RequestGate,
        sign_in: Sequence[BaseRoute],
    ) -> None:
        self._app, self._owner, self._gate = app, owner, gate
        self._sign_in = Router(list(sign_in)) if sign_in else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._gate(scope, receive, send)
        elif self._owner.alive(scope):
            await JSONResponse({"status": "ok"}, headers=NO_STORE)(scope, receive, send)
        elif scope["path"] == PROBE and scope["method"] in {"GET", "HEAD"}:
            found = await self._owner.readiness()
            reply = JSONResponse(
                {"ready": found.ready},
                status_code=200 if found.ready else 503,
                headers=NO_STORE,
            )
            await reply(scope, receive, send)
        elif not self._owner.serving:
            reply = JSONResponse(UNAVAILABLE, status_code=503, headers=NO_STORE)
            await reply(scope, receive, send)
        elif self._sign_in is not None and scope["path"].startswith(SIGN_IN):
            await self._sign_in(scope, receive, send)
        else:
            await self._gate(scope, receive, send)


class EmbeddedHost:
    def __init__(self, *_: object, **__: object) -> None:
        raise TypeError("an EmbeddedHost is made by EmbeddedHost.from_environment")

    @classmethod
    def _create(
        cls,
        deployment: Deployment,
        database: HostedConnection | str,
        *,
        origin: str,
        audit: Path,
        verifier: TokenVerifier | None,
        platform: Platform,
        bindings: DatabricksBindings | None = None,
        ledger_key: bytes | None = None,
        limits: Limits | None = None,
        liveness: str = "/healthz",
        realtime_keepalive: float = 15.0,
        host_material: bytes | None = None,
        identity_key: str | None = None,
    ) -> EmbeddedHost:
        host = object.__new__(cls)
        host._setup(
            deployment,
            database,
            origin,
            audit,
            verifier,
            platform,
            bindings,
            ledger_key,
            limits,
            liveness,
            realtime_keepalive,
            host_material,
            identity_key,
        )
        return host

    def _setup(
        self,
        deployment: Deployment,
        database: HostedConnection | str,
        origin: str,
        audit: Path,
        verifier: TokenVerifier | None,
        platform: Platform,
        bindings: DatabricksBindings | None,
        ledger_key: bytes | None,
        limits: Limits | None,
        liveness: str,
        realtime_keepalive: float,
        host_material: bytes | None,
        identity_key: str | None,
    ) -> None:
        if deployment.mode != EMBEDDED:
            raise ValueError("the deployment was not prepared for an embedded host")
        if not liveness.startswith("/") or liveness == "/":
            raise ValueError("invalid liveness path")
        if liveness.rstrip("/") == PROBE:
            raise ValueError("liveness path is reserved for readiness")
        self._origin, self._hostname = origin, hostname_of(origin)
        limits = limits or Limits()
        self._identities = DatabricksIdentities(
            deployment, verifier, token_ceiling=limits.token_seconds, platform=platform
        )
        self._serving = Serving(
            deployment,
            database,
            audit,
            self._identities,
            bindings,
            ledger_key,
            limits,
            host_material,
            identity_key,
        )
        self._liveness, self._keepalive = liveness, realtime_keepalive
        self._front: OptionsAnswer | None = None
        self._gated = self._fronted = self._draining = False
        self._started: Running | None = None
        self._router: Router | None = None

    @classmethod
    def from_environment(
        cls,
        bundle: Path,
        deployment: Path,
        *,
        bindings: DatabricksBindings | None = None,
    ) -> EmbeddedHost:
        platform = process_platform()
        admitted = admit(bundle, deployment)
        stores = admitted.stores
        budget = ConnectionBudget.from_environment(
            agents=stores is not None and stores.agent_schema is not None
        )
        return cls._create(
            admitted,
            connection_for(admitted.data, max_concurrent=budget.calls),
            origin=origin_from_environment(),
            audit=audit_from_environment(),
            verifier=verifier_from_environment(),
            platform=platform,
            bindings=bindings,
            ledger_key=key_from_environment(admitted),
            limits=Limits(
                budget.stores,
                budget.agents,
                token_seconds=token_seconds_from_environment(),
            ),
            host_material=material_from_environment(admitted),
            identity_key=identity_key_from_environment(admitted),
        )

    def gate(self, app: ASGIApp) -> ASGIApp:
        self._gated = True
        gate = RequestGate(
            app,
            self._identities,
            self._hostname,
            self._origin,
            lambda: None if self._started is None else self._started.log,
            {},
            invalid_as_400=False,
        )
        return _Front(app, self, gate, self._identities.source.routes())

    def front(self, app: ASGIApp) -> ASGIApp:
        self._front = OptionsAnswer(
            app,
            log=lambda: None if self._started is None else self._started.log,
            policy=cors_from_environment(),
            on_start=lambda: setattr(self, "_fronted", True),
        )
        return self._front

    def alive(self, scope: Scope) -> bool:
        return scope["path"] == self._liveness and scope["method"] in {"GET", "HEAD"}

    @property
    def serving(self) -> bool:
        return self._started is not None and not self._draining

    @asynccontextmanager
    async def open(self) -> AsyncGenerator[EmbeddedHost, None]:
        if not self._gated:
            raise RuntimeError("the request gate is not installed on the application")
        if not self._fronted:
            raise RuntimeError(
                "the application is not served through the host's front layer: "
                "serve batten.front(app), or call batten.serve(app)"
            )
        if self._started is not None:
            raise RuntimeError("the embedded host is already open")
        async with self._serving.running(lambda _log: None) as started:
            self._router, self._started = self._routes(started), started
            try:
                yield self
            finally:
                self._draining = True
                if self._front is not None:
                    await self._front.drain()
        self._started, self._router, self._draining = None, None, False

    def _routes(self, started: Running) -> Router:
        routes: list[BaseRoute] = [
            Route("/session", self._session),
            Route("/readiness", self._readiness),
            Route("/credentials", self._credentials),
            Route("/operations/{operation}", self._operation, methods=["POST"]),
        ]
        live = started.live
        if live is not None and live.realtime is not None:
            routes.append(
                realtime_route(
                    live.realtime.broker,
                    self._keepalive,
                    lambda: started.log,
                    "/realtime/{channel}",
                    admitted=self._identities.still_admitted,
                    person=self._identities.permanent_id,
                )
            )
        routes.extend(transfer_routes(started, "/transfers"))
        routes.extend(agent_routes(started, self._identities, self._origin, ""))
        return Router(routes)

    async def api(self, scope: Scope, receive: Receive, send: Send) -> None:
        router = self._router
        if router is None or "actor" not in scope.get("state", {}):
            await JSONResponse(UNAVAILABLE, status_code=503)(scope, receive, send)
            return
        await router(scope, receive, send)

    async def _session(self, request: Request) -> Response:
        return session_reply(self._identities, request)

    async def _credentials(self, request: Request) -> Response:
        return credentials_reply(self._identities, request, self._open().purposes)

    async def _readiness(self, request: Request) -> Response:
        found = await self.readiness()
        return JSONResponse(asdict(found), status_code=200 if found.ready else 503)

    async def _operation(self, request: Request) -> Response:
        started = self._open()
        try:
            return await operation_reply(
                started.host, request, self._serving.deployment.composed
            )
        except (ValueError, RecursionError):
            return JSONResponse({"status": "invalid"}, status_code=400)

    def _open(self) -> Running:
        if self._started is None or self._draining:
            raise RuntimeError("the embedded host is not open")
        return self._started

    @property
    def agent_store(self) -> PostgresResources | None:
        return self._open().agents

    async def invoke(
        self,
        request: Request,
        operation: str,
        inputs: dict[str, object],
        *,
        key: str | None = None,
        cursor: str | None = None,
    ) -> OperationOutcome:
        call = OperationCall(operation, inputs, _person(request), key, cursor=cursor)
        return await call_in_scope(
            self._open().host, call, self._serving.deployment.composed
        )

    async def start_session(
        self,
        request: Request,
        agent: str,
        held: Mapping[str, Sequence[str]],
        *,
        ref: str | None = None,
        title: str | None = None,
    ) -> str:
        runtime = self._open().runtime
        if runtime is None:
            raise ValueError("the release declares no agents")
        return await runtime.start_session(
            _person(request), agent, held, ref=ref, title=title
        )

    @asynccontextmanager
    async def capabilities(
        self, request: Request
    ) -> AsyncGenerator[InvocationContext, None]:
        started = self._open()
        if started.capabilities is None:
            raise ValueError("the deployment declares no capabilities")
        scope = await started.host.open_scope(_person(request), uuid.uuid4().hex)
        context = started.capabilities.context(scope)
        try:
            yield context
        finally:
            try:
                await context.aclose()
            finally:
                await started.host.close_scope(scope)

    async def readiness(self) -> Readiness:
        started = self._started
        token = "token" if self._identities.verifies_tokens else "headers"
        if started is None or started.family is None:
            return Readiness(False, "closed", "unknown", "unknown", "unknown", token)
        record = PostgresAudit(started.family.source, started.family.scope)
        audit = "ready" if await record.ready() else "unavailable"
        host = "draining" if self._draining else await started.host.readiness()
        tables = await _tables(started, audit == "ready")
        signed = self._identities.source.ready()
        return Readiness(
            host == "running"
            and audit == "ready"
            and tables in {"ready", "none"}
            and signed,
            host,
            audit,
            tables,
            "none" if started.agents is None else "open",
            token,
        )

    async def drain(self) -> None:
        self._draining = True
        if self._front is not None:
            await self._front.drain()
        if self._started is not None:
            await self._started.drain()

    def serve(self, app: ASGIApp) -> None:
        port = int(os.environ["DATABRICKS_APP_PORT"])
        serve(self.front(app), port, self.drain)


async def _tables(started: Running, reachable: bool) -> str:
    if started.tables is None:
        return "none"
    if not reachable:
        return "unavailable"
    try:
        return "ready" if await started.tables() else "changed"
    except Exception:
        return "unavailable"


def _person(request: Request) -> Actor:
    actor = getattr(request.state, "actor", None)
    if not isinstance(actor, Actor):
        raise RuntimeError("the request did not pass the gate")
    return cast(Actor, actor)


def job_main(
    bindings: Callable[[], DatabricksBindings], argv: Sequence[str] | None = None
) -> None:
    given = list(sys.argv[1:] if argv is None else argv)
    run_command("job", lambda arguments: job_command(arguments, bindings), given)


__all__ = [
    "AgentOperator",
    "DatabricksBindings",
    "EmbeddedHost",
    "Limits",
    "Readiness",
    "job_main",
    "serving_alias",
]
