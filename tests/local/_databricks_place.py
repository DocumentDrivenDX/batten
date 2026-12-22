"""One approved release with agents on local PostgreSQL 18, its fabricated worker and serving
endpoint, and the people who use it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx2 as httpx
import pytest
from _stream import free_port, serving
from agent_support import binding, limits
from batten.capabilities import ModelBindingConfig
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._agent_operator import AgentOperator
from batten.hosting.databricks._agent_store import provision_agent_schema
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._credentials import ForwardedCredentials
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._model_serving import serving_alias
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.hosting.databricks.identity import TokenVerifier
from batten.model import Budget
from batten.permissions import PermissionsError
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.umf_postgres.hosted import HostedConnection
from pgsupport import LOGIN, PgServer
from starlette.applications import Starlette
from starlette.routing import Mount
from test_databricks_capabilities import Provider, approve
from test_databricks_embedded import KEY, SUBMIT
from test_databricks_jobs_deployment import build
from test_databricks_realtime import HOST, ORIGIN

PEOPLE = {"ana": "1", "ben": "2"}
TOOL = {
    "operation": "submit",
    "description": "Submit a fabricated note.",
    "schema": {
        "type": "object",
        "properties": {"note": {"type": "string"}},
        "required": ["note"],
        "additionalProperties": False,
    },
}
SETTINGS: dict[str, object] = {
    "model": {
        "aliases": [{"id": "assistant", "purpose": "p", "max_output_tokens": 64}]
    },
    "agents": {
        "agents": [
            {
                "id": "helper",
                "version": "0.1.0",
                "title": "Helper",
                "instructions": "Help with fabricated notes.",
                "alias": "assistant",
                "tools": [TOOL],
                "max_steps": 4,
            }
        ]
    },
    "stores": {
        "schema": "batten_store",
        "components": ["audit", "permissions", "model"],
        "sharesApplicationData": True,
        "agent": {"schema": "batten_agent"},
    },
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def headers(person: str, token: bool = True) -> dict[str, str]:
    found = {
        "x-forwarded-email": f"{person}@example.org",
        "x-forwarded-user": f"{PEOPLE[person]}@456",
        "x-forwarded-host": HOST,
        "origin": ORIGIN,
    }
    return {**found, "x-forwarded-access-token": f"tok-{person}"} if token else found


class Worker(Provider):
    """The worker, and whose token was live while it ran."""

    def __init__(self) -> None:
        super().__init__()
        self.held: list[str | None] = []

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.held.append(await ForwardedCredentials().credential(call.actor))
        return await super().invoke(call)


class Endpoint(httpx.AsyncBaseTransport):
    """A serving endpoint that asks for the tool, then answers. `gate` holds every reply."""

    def __init__(self) -> None:
        self.authorization: list[str | None] = []
        self.traces: set[str | None] = set()
        self.bodies: list[dict[str, Any]] = []
        self.urls: set[str] = set()
        self.gate = asyncio.Event()
        self.gate.set()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.authorization.append(request.headers.get("authorization"))
        self.traces.add(request.headers.get("traceparent"))
        body = json.loads(request.content)
        self.bodies.append(body)
        self.urls.add(str(request.url))
        if "parallel_tool_calls" in body:  # as a Claude endpoint on Databricks does
            return httpx.Response(400, json={"error_code": "BAD_REQUEST"})
        await self.gate.wait()
        if body["messages"][-1]["role"] == "tool":
            deltas: list[dict[str, Any]] = [{"content": "Noted"}, {"content": " it."}]
            reason = "stop"
        else:
            call = {"name": "submit", "arguments": '{"note": "fabricated"}'}
            tool = {"index": 0, "id": "c1", "type": "function", "function": call}
            deltas, reason = [{"role": "assistant", "tool_calls": [tool]}], "tool_calls"
        frames = [self._frame(delta, None) for delta in deltas]
        frames.append(
            self._frame(
                {},
                reason,
                {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            )
        )
        stream = "".join(f"data: {json.dumps(f)}\n\n" for f in frames)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=f"{stream}data: [DONE]\n\n".encode(),
            request=request,
        )

    @staticmethod
    def _frame(
        delta: dict[str, Any], reason: str | None, usage: dict[str, int] | None = None
    ) -> dict[str, Any]:
        return {
            "id": "r1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "chat-small",
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
            **({"usage": usage} if usage else {}),
        }


def embedding(host: EmbeddedHost) -> Starlette:
    """An application that embeds the host and adds no route of its own."""

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with host.open():
            yield

    app = Starlette(lifespan=lifespan, routes=[Mount("/api", app=host.api)])
    app.add_middleware(host.gate)
    return app


class Place:
    """One approved release, its database and its serving endpoint, for several instances."""

    def __init__(
        self,
        path: Path,
        server: PgServer,
        database: str,
        settings: dict[str, object] = SETTINGS,
    ) -> None:
        self.path, self.server, self.database = path, server, database
        self.settings = settings
        self.worker, self.endpoint = Worker(), Endpoint()
        self.hosts: list[EmbeddedHost] = []
        self.verifier: TokenVerifier | None = None

    def deployment(self, mode: str = "embedded") -> Deployment:
        return load(*self.release(mode))

    def roster(self) -> dict[str, object]:
        """The approved environment's people: everybody in `PEOPLE`, as members."""
        people = [
            {"principal": f"user:{n}@example.org", "subject": f"{i}@456", "key": n}
            for n, i in PEOPLE.items()
        ]
        return {
            "identityBindings": people,
            "roles": [
                {"role": "member", "principals": [p["principal"] for p in people]}
            ],
        }

    def release(self, mode: str) -> tuple[Path, Path, str]:
        """The deployment directory, the bundle and the pin an operator approves."""
        archive, directory, pin = build(
            self.path, None, self.roster(), self.settings, (SUBMIT,), mode
        )
        return directory, archive, pin

    def bindings(self) -> DatabricksBindings:
        async def application() -> str:
            return "Bearer app-token"

        alias = serving_alias(
            "chat-small",
            Budget(100_000),
            limits()[1],
            workspace="workspace.example.org",
            identity="caller",
            authorization=application,
            transport=self.endpoint,
        )
        return DatabricksBindings(
            model=ModelBindingConfig({"assistant": alias}),
            agents=AgentOperator(binding()),
        )

    @property
    def conninfo(self) -> str:
        return self.server.conninfo(LOGIN, self.database)

    def embedded(
        self, audit: Path, bindings: DatabricksBindings | None = None, **more: Any
    ) -> EmbeddedHost:
        return EmbeddedHost(
            self.deployment(),
            self.conninfo,
            origin=ORIGIN,
            audit=audit,
            verifier=self.verifier,
            ledger_key=KEY,
            bindings=bindings or self.bindings(),
            **more,
        )

    def standalone(self, audit: Path) -> Starlette:
        return create_app(
            self.deployment("standalone"),
            self.conninfo,
            ORIGIN,
            audit,
            bindings=self.bindings(),
            ledger_key=KEY,
        )

    @asynccontextmanager
    async def instance(
        self, bindings: DatabricksBindings | None = None, **more: Any
    ) -> AsyncGenerator[str]:
        """The address of one running App instance that embeds the host."""
        host = self.embedded(Path(mkdtemp(dir=self.path)), bindings, **more)
        self.hosts.append(host)
        port = free_port()
        async with serving(embedding(host), port):
            yield f"http://127.0.0.1:{port}/api"

    async def prepare(self) -> None:
        """Provision the agent schema and approve what the release asks for."""
        deployment = self.deployment()
        admin = HostedConnection(self.server.conninfo("postgres", self.database))
        agents = "agents" in self.settings
        if agents:
            await provision_agent_schema(deployment, admin, [LOGIN])
        serving_ = _serving.Serving(
            deployment,
            self.conninfo,
            self.path / "first",
            _serving.DatabricksIdentities(deployment, self.verifier),
            self.bindings() if agents else None,
            KEY,
            (),
            _serving.Limits(),
        )
        with pytest.raises(PermissionsError, match="permission_pending"):
            async with serving_.running(lambda _log: None):
                pass
        source = ConnectionSource(SourceSettings(self.conninfo, "batten_store"))
        try:
            store = PostgresEventStore(source, keys=LedgerKeys(KEY))
            await approve(store, deployment)  # ty: ignore[invalid-argument-type]
        finally:
            await source.aclose()


@pytest.fixture
async def place(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Place:
    """A parameter, if given, is the release's settings instead of `SETTINGS`."""
    settings = getattr(request, "param", SETTINGS)
    found = Place(tmp_path, pg_server, new_database(True), settings)

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Worker, Path]]:
        yield found.worker, Path(mkdtemp(dir=tmp_path))

    monkeypatch.setattr(_serving, "stage", stage)
    await found.prepare()
    return found


class Person:
    """One signed-in person's browser."""

    def __init__(self, http: httpx.AsyncClient, name: str, token: bool = True) -> None:
        self.http, self.headers = http, headers(name, token)
        self.following: list[str] = []

    async def json(self, method: str, url: str, body: object = None) -> Any:
        reply = await self.http.request(method, url, json=body, headers=self.headers)
        assert reply.status_code < 300, (reply.status_code, reply.text)
        return reply.json()

    async def start(self, api: str) -> tuple[str, str]:
        made = {"request_id": "c1", "spec": "helper"}
        session = (await self.json("POST", f"{api}/agent/sessions", made))["id"]
        sent = {"text": "Note it", "request_id": f"r-{session}"}
        turn = await self.json("POST", f"{api}/agent/sessions/{session}/turns", sent)
        return session, turn["turn_id"]

    async def follow(self, api: str, session: str, until: str) -> str:
        """The session's event stream, read until it shows `until`."""
        url, seen = f"{api}/agent/events?session_id={session}&since=0", ""
        async with (
            asyncio.timeout(20),
            self.http.stream("GET", url, headers=self.headers) as events,
        ):
            assert events.status_code == 200
            async for text in events.aiter_text():
                if not seen:
                    self.following.append(api)
                seen += text
                if until in seen:
                    return seen
        return seen

    async def result(self, api: str, session: str, turn: str) -> dict[str, Any]:
        for _ in range(200):
            url = f"{api}/agent/sessions/{session}/turns/{turn}"
            reply = await self.http.get(url, headers=self.headers)
            found = reply.json() if reply.status_code == 200 else None
            if found and found.get("stop_reason"):
                return found
            await asyncio.sleep(0.05)
        raise AssertionError("the turn did not end")


@pytest.fixture
async def http() -> AsyncGenerator[httpx.AsyncClient]:
    async with httpx.AsyncClient(timeout=20) as client:
        yield client
