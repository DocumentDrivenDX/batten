"""Agents on the Databricks host, on local PostgreSQL 18 with a fabricated endpoint."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from _stream import eventually, free_port, serving
from agent_support import binding, limits
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor as HostActor
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._agent_operator import AgentOperator
from batten.hosting.databricks._agent_store import provision_agent_schema
from batten.hosting.databricks._agents import _Recovering
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._credentials import ForwardedCredentials
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._model_serving import serving_alias
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.model import Budget
from batten.permissions import PermissionsError
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from batten.umf_postgres.hosted import HostedConnection
from pgsupport import LOGIN, PgServer
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Mount
from test_databricks_capabilities import Provider, approve
from test_databricks_embedded import KEY, SUBMIT
from test_databricks_jobs_deployment import build
from test_databricks_realtime import HOST, ORIGIN

pytestmark = pytest.mark.integration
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


class Place:
    """One approved release, its database and its serving endpoint, for several instances."""

    def __init__(self, path: Path, server: PgServer, database: str) -> None:
        self.path, self.server, self.database = path, server, database
        self.worker, self.endpoint = Worker(), Endpoint()
        self.hosts: list[EmbeddedHost] = []

    def deployment(self, mode: str = "embedded") -> Deployment:
        people = [
            {"principal": f"user:{n}@example.org", "subject": f"{i}@456", "key": n}
            for n, i in PEOPLE.items()
        ]
        roster = {
            "identityBindings": people,
            "roles": [
                {"role": "member", "principals": [p["principal"] for p in people]}
            ],
        }
        archive, directory, pin = build(
            self.path, None, roster, SETTINGS, (SUBMIT,), mode
        )
        return load(directory, archive, pin)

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

    @asynccontextmanager
    async def instance(
        self, bindings: DatabricksBindings | None = None, **more: Any
    ) -> AsyncGenerator[str]:
        """The address of one running App instance that embeds the host."""
        host = EmbeddedHost(
            self.deployment(),
            self.conninfo,
            origin=ORIGIN,
            audit=Path(mkdtemp(dir=self.path)),
            verifier=None,
            ledger_key=KEY,
            bindings=bindings or self.bindings(),
            **more,
        )

        self.hosts.append(host)

        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
            async with host.open():
                yield

        app = Starlette(lifespan=lifespan, routes=[Mount("/api", app=host.api)])
        app.add_middleware(host.gate)
        port = free_port()
        async with serving(app, port):
            yield f"http://127.0.0.1:{port}/api"

    async def prepare(self) -> None:
        """Provision the agent schema and approve what the release asks for."""
        deployment = self.deployment()
        admin = HostedConnection(self.server.conninfo("postgres", self.database))
        await provision_agent_schema(deployment, admin, [LOGIN])
        serving_ = _serving.Serving(
            deployment,
            self.conninfo,
            self.path / "first",
            _serving.DatabricksIdentities(deployment),
            self.bindings(),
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> Place:
    found = Place(tmp_path, pg_server, new_database(True))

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


async def test_turns_call_the_model_and_the_tool_as_the_person_who_started_them(
    place: Place, http: httpx.AsyncClient
) -> None:
    """Two people on two instances. The model answers only after both requests that started
    the turns have ended, and each person follows on the instance that does not run the turn."""
    place.endpoint.gate.clear()
    ana, ben = Person(http, "ana"), Person(http, "ben")
    async with place.instance() as one, place.instance() as two:
        report = await ana.json("GET", f"{one}/credentials")
        assert set(report["purposes"]) == {"model"}
        (hers, first), (theirs, second) = await asyncio.gather(
            ana.start(one), ben.start(two)
        )
        await eventually(lambda: len(place.endpoint.bodies) == 2)
        near = asyncio.create_task(ana.follow(one, hers, "turn_ended"))
        far = asyncio.create_task(ana.follow(two, hers, "turn_ended"))
        await eventually(lambda: len(ana.following) == 2)
        place.endpoint.gate.set()
        streamed, replayed = await asyncio.gather(near, far)
        assert (
            "reply_text" in streamed
        )  # only the instance that runs the turn has the text
        assert "entries_appended" in replayed
        ended = await ana.result(two, hers, first)
        assert ended["stop_reason"] == "final"
        assert ended["messages"][-1]["content"] == "Noted it."
        assert (await ben.result(one, theirs, second))["stop_reason"] == "final"
        other = await http.get(f"{one}/agent/sessions/{hers}", headers=ben.headers)
        assert other.status_code == 404
    assert sorted(map(str, place.endpoint.authorization)) == (
        ["Bearer tok-ana"] * 2 + ["Bearer tok-ben"] * 2
    )
    assert place.endpoint.urls == {
        "https://workspace.example.org/serving-endpoints/chat/completions"
    }
    assert {b["model"] for b in place.endpoint.bodies} == {"chat-small"}
    assert dict(
        zip((c.actor.subject for c in place.worker.calls), place.worker.held)
    ) == {"user:ana@example.org": "tok-ana", "user:ben@example.org": "tok-ben"}
    assert _spent(place) == 4 * 15


def _spent(place: Place) -> int:
    with psycopg.connect(place.server.conninfo("postgres", place.database)) as db:
        row = db.execute("SELECT sum(tokens) FROM batten_store.model_spend").fetchone()
    assert row is not None
    return int(row[0])


async def test_without_the_persons_token_no_model_is_called(
    place: Place, http: httpx.AsyncClient
) -> None:
    ana = Person(http, "ana", token=False)
    async with place.instance() as one:
        session, turn = await ana.start(one)
        assert (await ana.result(one, session, turn))["stop_reason"] != "final"
    assert place.endpoint.bodies == [] and place.worker.calls == []


async def test_a_turn_keeps_the_token_no_longer_than_the_ceiling(
    place: Place, http: httpx.AsyncClient
) -> None:
    """The first model call is sent in time; the ceiling passes before the tool runs."""
    place.endpoint.gate.clear()
    ana = Person(http, "ana")
    limit = _serving.Limits(token_seconds=1.5)
    async with place.instance(limits=limit) as one:
        session, turn = await ana.start(one)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        await asyncio.sleep(1.6)
        place.endpoint.gate.set()
        assert (await ana.result(one, session, turn))["stop_reason"] != "final"
    assert place.endpoint.authorization == ["Bearer tok-ana"]
    assert place.worker.held == [None]


async def test_a_sibling_of_the_turn_loses_the_token_with_the_request(
    place: Place, http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The host's own route starts a task beside the turn. The turn is still waiting for the
    model, and so still has the token, when that task looks."""
    place.endpoint.gate.clear()
    look = asyncio.Event()
    siblings: list[asyncio.Task[str | None]] = []
    real = _Recovering.actor_for

    async def beside(person: HostActor) -> str | None:
        await look.wait()
        return await ForwardedCredentials().credential(person)

    async def actor_for(self: _Recovering, request: Request) -> Any:
        siblings.append(asyncio.create_task(beside(request.state.actor)))
        return await real(self, request)

    monkeypatch.setattr(_Recovering, "actor_for", actor_for)
    ana = Person(http, "ana")
    async with place.instance() as one:
        session, turn = await ana.start(one)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        look.set()
        assert set(await asyncio.gather(*siblings)) == {None} and len(siblings) == 2
        place.endpoint.gate.set()
        assert (await ana.result(one, session, turn))["stop_reason"] == "final"
    assert set(place.endpoint.authorization) == {"Bearer tok-ana"}
    assert place.worker.held == ["tok-ana"]
    # Each of the two model calls names a span of its own.
    assert len(place.endpoint.traces) == 2 and None not in place.endpoint.traces


async def test_the_standalone_host_serves_the_same_api(
    place: Place, http: httpx.AsyncClient
) -> None:
    app = create_app(
        place.deployment("standalone"),
        place.conninfo,
        ORIGIN,
        place.path / "audit",
        bindings=place.bindings(),
        ledger_key=KEY,
    )
    port, ana = free_port(), Person(http, "ana")
    async with serving(app, port):
        api = f"http://127.0.0.1:{port}/api"
        session, turn = await ana.start(api)
        assert (await ana.result(api, session, turn))["stop_reason"] == "final"
        elsewhere = {**ana.headers, "origin": "https://evil.test"}
        refused = await http.post(f"{api}/agent/sessions", json={}, headers=elsewhere)
        assert refused.status_code == 403
        assert (await http.get(f"{api}/agent/sessions")).status_code == 403


async def test_a_drain_cancels_the_turn_and_ends_its_stream(
    place: Place, http: httpx.AsyncClient
) -> None:
    """The session goes on from another instance."""
    place.endpoint.gate.clear()
    ana = Person(http, "ana")
    async with place.instance() as one:
        session, turn = await ana.start(one)
        await eventually(lambda: len(place.endpoint.bodies) == 1)
        stream = asyncio.create_task(ana.follow(one, session, "never"))
        await eventually(lambda: len(ana.following) == 1)
        await place.hosts[-1].drain()
        await stream
    place.endpoint.gate.set()
    async with place.instance() as two:
        assert (await ana.result(two, session, turn))["stop_reason"] == "cancelled"
        url = f"{two}/agent/sessions/{session}/turns"
        again = await ana.json("POST", url, {"text": "Again", "request_id": "r2"})
        ended = await ana.result(two, session, again["turn_id"])
        assert ended["stop_reason"] == "final"
