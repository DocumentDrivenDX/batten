"""Embed a Batten host in an application that owns the HTTP app (CONTRACT-004 `embedded`).

The application is the ASGI root of a Databricks App and keeps its own routes. It installs the
request gate, opens the host in its lifespan, and mounts Batten's routes where it likes:

    batten = EmbeddedHost.from_environment(Path("app.bab"), Path("deployment"))

    @asynccontextmanager
    async def lifespan(app):
        async with batten.open():
            yield

    app = Starlette(lifespan=lifespan, routes=[Mount("/api", batten.api), ...])
    app.add_middleware(batten.gate)
    batten.serve(app)

Every request to every route then needs a signed-in person, whom a handler finds as
`request.state.actor`. The one exception is the liveness path. A host whose gate was not
installed does not open."""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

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
    authors_from_environment,
    key_from_environment,
    material_from_environment,
    origin_from_environment,
    token_seconds_from_environment,
    verifier_from_environment,
)
from ._gate import NO_STORE, RequestGate
from ._job_command import job_command
from ._model_serving import serving_alias
from ._realtime import realtime_route
from ._relational import ConnectionBudget, connection_for
from ._routes import (
    call_in_scope,
    credentials_reply,
    operation_reply,
    session_reply,
)
from ._server import serve
from ._serving import Limits, Running, Serving, agent_routes, end_streams, hostname_of
from ._unreached import run_command
from .identity import DatabricksIdentities, TokenVerifier

if TYPE_CHECKING:
    from tether.client.postgres import PostgresResources

DRAIN_SECONDS = 10  # an App has 15 s between SIGTERM and SIGKILL
UNAVAILABLE = {"status": "unavailable", "code": "unavailable"}


@dataclass(frozen=True)
class Readiness:
    """What the host can do now. `audit` is the durable record: the host takes no call that
    it cannot record. `agent_store` is `none` when the deployment names no agent schema;
    it was verified when the host started and is not asked again. `identity` says who vouches
    for a request: the workspace (`token`) or only the Apps proxy (`headers`)."""

    ready: bool
    host: str
    audit: str
    agent_store: str
    identity: str


class _Front:
    """The application's outermost layer: liveness, then nothing while the host is not open,
    then the request gate."""

    def __init__(self, app: ASGIApp, owner: EmbeddedHost, gate: RequestGate) -> None:
        self._app, self._owner, self._gate = app, owner, gate

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._gate(scope, receive, send)
        elif self._owner.alive(scope):
            await JSONResponse({"status": "ok"}, headers=NO_STORE)(scope, receive, send)
        elif not self._owner.serving:
            reply = JSONResponse(UNAVAILABLE, status_code=503, headers=NO_STORE)
            await reply(scope, receive, send)
        else:
            await self._gate(scope, receive, send)


class EmbeddedHost:
    """One deployment's host inside an application. Open it once at a time."""

    def __init__(
        self,
        deployment: Deployment,
        database: HostedConnection | str,
        *,
        origin: str,
        audit: Path,
        verifier: TokenVerifier | None,
        bindings: DatabricksBindings | None = None,
        ledger_key: bytes | None = None,
        authors: tuple[str, ...] = (),
        limits: Limits | None = None,
        liveness: str = "/healthz",
        realtime_keepalive: float = 15.0,
        host_material: bytes | None = None,
    ) -> None:
        """`verifier` has no default: None trusts the Apps proxy's headers alone, and that is
        the operator's choice. `liveness` answers without a person and says only `ok`.
        `host_material` is needed when the deployment serves UMF tables."""
        if deployment.mode != EMBEDDED:
            raise ValueError("the deployment was not prepared for an embedded host")
        if not liveness.startswith("/") or liveness == "/":
            raise ValueError("invalid liveness path")
        self._origin, self._hostname = origin, hostname_of(origin)
        limits = limits or Limits()
        self._identities = DatabricksIdentities(
            deployment, verifier, token_ceiling=limits.token_seconds
        )
        self._serving = Serving(
            deployment,
            database,
            audit,
            self._identities,
            bindings,
            ledger_key,
            authors,
            limits,
            host_material,
        )
        self._liveness, self._keepalive = liveness, realtime_keepalive
        self._gated = self._draining = False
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
        """The host for a pinned deployment, configured by the same variables as the
        standalone host."""
        admitted = admit(bundle, deployment)
        stores = admitted.stores
        budget = ConnectionBudget.from_environment(
            agents=stores is not None and stores.agent_schema is not None
        )
        return cls(
            admitted,
            connection_for(admitted.data, max_concurrent=budget.calls),
            origin=origin_from_environment(),
            audit=audit_from_environment(),
            verifier=verifier_from_environment(),
            bindings=bindings,
            ledger_key=key_from_environment(admitted),
            authors=authors_from_environment(),
            limits=Limits(
                budget.stores,
                budget.agents,
                token_seconds=token_seconds_from_environment(),
            ),
            host_material=material_from_environment(admitted),
        )

    def gate(self, app: ASGIApp) -> ASGIApp:
        """The middleware: `app.add_middleware(batten.gate)`. Add it last, so that it runs
        first; anything outside it sees requests nobody has checked."""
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
        return _Front(app, self, gate)

    def alive(self, scope: Scope) -> bool:
        return scope["path"] == self._liveness and scope["method"] in {"GET", "HEAD"}

    @property
    def serving(self) -> bool:
        return self._started is not None and not self._draining

    @asynccontextmanager
    async def open(self) -> AsyncGenerator[EmbeddedHost, None]:
        """Run the host while the block runs. It refuses to start without the gate, without
        its provisioned stores, or while a required permission is not approved. It never
        migrates anything."""
        if not self._gated:
            raise RuntimeError("the request gate is not installed on the application")
        if self._started is not None:
            raise RuntimeError("the embedded host is already open")
        async with self._serving.running(lambda _log: None) as started:
            self._router, self._started = self._routes(started), started
            try:
                yield self
            finally:
                self._draining = True
        # Not reached when the host could not close: it then stays unavailable.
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
                )
            )
        # Last: it matches every path.
        routes.extend(agent_routes(started, self._identities, self._origin, ""))
        return Router(routes)

    async def api(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Batten's own routes, to mount: `session`, `credentials`, `readiness`,
        `operations/<operation>` and, when the release declares them, `realtime/<channel>` and
        the agent API at `agent/...`."""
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
        """The agent session store, when the stores binding names an agent schema."""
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
        """Invoke an operation from one of the application's own routes, as the person who
        sent `request`. The same checks and the same record apply as on Batten's route.
        `key` is the idempotency key, which an operation that changes data needs; `cursor`
        is the one a listing returned, for its next page."""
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
        """Start an agent session about the resources in `held`, from one of the application's
        own routes, for the person who sent `request`. The application resolves the ids; a
        browser cannot set them on Batten's agent routes. See `AgentRuntime.start_session`."""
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
        """The declared capabilities for one of the application's own routes, as the person
        who sent `request`, until the block ends or the host's time limit passes. Each call
        is checked against the permission ledger and recorded, as in a hook."""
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
            return Readiness(False, "closed", "unknown", "unknown", token)
        record = PostgresAudit(started.family.source, started.family.scope)
        audit = "ready" if await record.ready() else "unavailable"
        host = "draining" if self._draining else await started.host.readiness()
        return Readiness(
            host == "running" and audit == "ready",
            host,
            audit,
            "none" if started.agents is None else "open",
            token,
        )

    async def drain(self) -> None:
        """Take no new requests, end every event stream and close the agents. Calls that are
        running go on until the host closes; an agent turn is cancelled."""
        self._draining = True
        if self._started is not None:
            await end_streams(self._started.live)
            if self._started.runtime is not None:
                await self._started.runtime.aclose()

    def serve(self, app: ASGIApp) -> None:
        """Serve the application on the port Databricks gives it, and drain on SIGTERM."""
        port = int(os.environ["DATABRICKS_APP_PORT"])
        serve(app, port, self.drain, timeout_graceful_shutdown=DRAIN_SECONDS)


def _person(request: Request) -> Actor:
    actor = getattr(request.state, "actor", None)
    if not isinstance(actor, Actor):
        raise RuntimeError("the request did not pass the gate")
    return cast(Actor, actor)


def job_main(
    bindings: Callable[[], DatabricksBindings], argv: Sequence[str] | None = None
) -> None:
    """Run one declared job function with the application's own bindings, as the bound service
    principal. Call it from a wheel entry point of the application; the arguments are those
    `job-definitions --entry-point PACKAGE:NAME` prints.

    Everything `batten-databricks job` enforces holds here too. `bindings` is called once the
    job's settings are in the environment and the workspace has named the bound principal.
    It returns when the function succeeded, else it raises `SystemExit` (1 for a run that did
    not succeed, 2 for a refusal)."""
    given = list(sys.argv[1:] if argv is None else argv)
    run_command("job", lambda arguments: job_command(arguments, bindings), given)


# With what an application binds, so that it imports no private module.
__all__ = [
    "AgentOperator",
    "DatabricksBindings",
    "EmbeddedHost",
    "Limits",
    "Readiness",
    "job_main",
    "serving_alias",
]
