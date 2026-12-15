"""Realtime streams through the deployed Databricks app, over a real socket.

The release is admitted and the capabilities composed behind a permission ledger, as on the
host; the PostgreSQL worker is replaced by a fake. Nothing here ran against a Databricks
workspace, its proxy, or a PostgreSQL database."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx2 as httpx
import pytest
from _stream import eventually, free_port, serving
from batten.capabilities import RealtimeBindingConfig
from batten.capabilities.compose import LateGate
from batten.hosting.databricks import __main__ as main
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._capabilities import (
    DatabricksBindings,
    NoCredentials,
    compose_capabilities,
)
from batten.hosting.databricks._deployment import Deployment
from batten.hosting.databricks._server import DrainingServer
from batten.hosting.databricks.identity import TokenVerifier
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from batten.realtime import AudienceAccess, Broker, Limits, RealtimeError
from test_databricks_capabilities import DurableStore, Provider, approve, deploy
from test_databricks_jobs_deployment import Log
from test_local_realtime import Reader
from uvicorn import Server

HOST = "app.example.cloud.databricks.com"
ORIGIN = f"https://{HOST}"
SIGNED_IN = {
    "x-forwarded-email": "person@example.org",
    "x-forwarded-user": "123@456",
    "x-forwarded-host": HOST,
}
OPS = Approver("ops", frozenset({"operator"}))
SETTINGS = {
    "realtime": {
        "channels": [
            {"id": "invoices", "payload": "invoice-event"},
            {"id": "inbox", "payload": "notice", "scope": "user"},
        ]
    }
}
PEOPLE = {"user:person@example.org"}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


@dataclass
class Running:
    broker: Broker
    store: DurableStore
    port: int
    client: httpx.AsyncClient
    server: Server
    deployment: Deployment


async def ask_and_approve(
    deployment: Deployment, bindings: DatabricksBindings, store: DurableStore
) -> None:
    """The host submits the manifest's requests and refuses while they are pending."""
    with pytest.raises(PermissionsError, match="permission_pending"):
        await compose_capabilities(
            deployment, bindings, NoCredentials(), Log(), Provider(), LateGate()
        )
    await approve(store, deployment)


def staged(tmp_path: Path):
    @contextmanager
    def stage(
        deployment: object, dsn: str, people: object = None
    ) -> Generator[tuple[Provider, Path]]:
        yield Provider(), tmp_path

    return stage


@asynccontextmanager
async def running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    audiences: dict | None = None,
    limits: Limits = Limits(),
    keepalive: float = 15.0,
    verifier: TokenVerifier | None = None,
) -> AsyncGenerator[Running, None]:
    monkeypatch.setattr(_serving, "stage", staged(tmp_path))
    deployment = deploy(tmp_path, SETTINGS)
    store = DurableStore()
    access = AudienceAccess(audiences or {"invoices": "everyone"}, PEOPLE.__contains__)
    broker = Broker(access, limits=limits)
    bindings = DatabricksBindings(store, realtime=RealtimeBindingConfig(broker))
    await ask_and_approve(deployment, bindings, store)
    app = main.create_app(
        deployment,
        "dsn",
        ORIGIN,
        tmp_path / "audit",
        bindings,
        keepalive,
        verifier,
    )
    port = free_port()
    async with (
        serving(app, port, make=lambda c: DrainingServer(c, broker.aclose)) as server,
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", headers=SIGNED_IN, timeout=10
        ) as client,
    ):
        yield Running(broker, store, port, client, server, deployment)


async def test_refusals_over_the_deployed_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(
        tmp_path, monkeypatch, {"invoices": frozenset({"user:other@example.org"})}
    ) as app:
        wrong_host = {**SIGNED_IN, "x-forwarded-host": "evil.example.com"}
        stranger = {**SIGNED_IN, "x-forwarded-email": "stranger@example.org"}
        for path, headers, status in (
            ("invoices", {"x-forwarded-host": HOST}, 403),  # no identity
            ("invoices", wrong_host, 403),
            ("invoices", stranger, 403),
            ("invoices", SIGNED_IN, 403),  # a person, but not in the audience
            ("nope", SIGNED_IN, 404),
        ):
            reply = await app.client.get(f"/api/realtime/{path}", headers=headers)
            assert reply.status_code == status
        assert app.broker.count() == 0
    audit = (tmp_path / "audit/audit.jsonl").read_text()
    assert "realtime:subscribe:invoices" in audit and "permission_denied" in audit


async def test_a_person_receives_messages_and_a_disconnect_removes_the_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(tmp_path, monkeypatch) as app:
        async with app.client.stream("GET", "/api/realtime/invoices") as response:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"  # the gate's header
            assert response.headers["content-type"].startswith("text/event-stream")
            reader = Reader(response)
            await reader.until(b": open\n\n")
            assert app.broker.count() == 1
            sent = app.broker.publish(app.broker.spec("invoices"), {"id": "i1"}, None)
            assert sent == 1
            got = await reader.until(b"i1")
            body = json.loads(got.split(b"data: ", 1)[1].split(b"\n\n")[0])
            assert body["channel"] == "invoices" and body["value"] == {"id": "i1"}
        # The client hung up through `request_gate`: nothing keeps the subscription.
        await eventually(lambda: app.broker.count() == 0, timeout=1.0)


async def test_a_user_channel_reaches_only_the_person_it_is_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(tmp_path, monkeypatch) as app:
        async with app.client.stream("GET", "/api/realtime/inbox") as response:
            reader = Reader(response)
            await reader.until(b": open\n\n")
            spec = app.broker.spec("inbox")
            assert app.broker.publish(spec, {"t": 1}, "user:person@example.org") == 1
            assert app.broker.publish(spec, {"t": 2}, "user:other@example.org") == 0
            assert b'"t": 1' in await reader.until(b'"t": 1')
            assert b'"t": 2' not in reader.seen


async def test_a_revoked_permission_ends_the_stream_at_the_next_keepalive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(tmp_path, monkeypatch, keepalive=0.1) as app:
        async with app.client.stream("GET", "/api/realtime/invoices") as response:
            reader = Reader(response)
            await reader.until(b": keepalive\n\n")
            await revoke(app, "realtime/channel/invoices")
            await asyncio.wait_for(reader.rest(), 3)
        await eventually(lambda: app.broker.count() == 0)
        reply = await app.client.get("/api/realtime/invoices")
        assert reply.status_code == 403  # the ledger refuses a new subscribe too
    audit = (tmp_path / "audit/audit.jsonl").read_text()
    assert '"revoked"' in audit


async def revoke(app: Running, key: str) -> None:
    ledger = Ledger(app.store, Policy())
    revision = app.deployment.artifact
    grants = await ledger.grants(revision.id, revision.digest)
    item = next(i for i in grants.items if i.key == key)
    await ledger.revoke(ledger._state.granted[item.request], "audit finding", OPS)


async def test_a_person_over_the_cap_gets_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits = Limits(subscribers_per_subject=1)
    async with running(tmp_path, monkeypatch, limits=limits) as app:
        async with app.client.stream("GET", "/api/realtime/invoices") as first:
            reader = Reader(first)  # kept: dropping it would close the stream
            await reader.until(b": open\n\n")
            reply = await app.client.get("/api/realtime/invoices")
            assert reply.status_code == 429 and reply.json() == {"code": "backpressure"}


async def test_shutdown_ends_open_streams_within_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(tmp_path, monkeypatch) as app:
        async with app.client.stream("GET", "/api/realtime/invoices") as response:
            reader = Reader(response)
            await reader.until(b": open\n\n")
            started = time.monotonic()
            app.server.should_exit = True
            tail = await asyncio.wait_for(reader.rest(), 5)
            assert b": closed\n\n" in tail and time.monotonic() - started < 5
        assert app.broker.count() == 0


async def test_a_declared_channel_without_a_broker_refuses_the_host(
    tmp_path: Path,
) -> None:
    deployment = deploy(tmp_path, SETTINGS)
    store = DurableStore()
    ready = DatabricksBindings(store)
    await ask_and_approve(deployment, ready, store)
    with pytest.raises(RealtimeError, match="capability_unavailable"):
        await compose_capabilities(
            deployment, ready, NoCredentials(), Log(), Provider(), LateGate()
        )


class Vouches:
    """A workspace that attributes a token to one person, or to nobody."""

    def __init__(self, found: tuple[str, str] | None) -> None:
        self.found = found

    async def __call__(self, token: str) -> tuple[str, str] | None:
        return self.found


async def test_a_stream_needs_the_forwarded_token_when_a_verifier_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = Vouches(("123", "person@example.org"))
    async with running(tmp_path, monkeypatch, verifier=mine) as app:
        bare = await app.client.get("/api/realtime/invoices")
        assert bare.status_code == 403  # no token
        token = {"x-forwarded-access-token": "tok"}
        async with app.client.stream(
            "GET", "/api/realtime/invoices", headers=token
        ) as response:
            assert response.status_code == 200
            reader = Reader(response)
            await reader.until(b": open\n\n")
    (tmp_path / "b").mkdir()
    async with running(tmp_path / "b", monkeypatch, verifier=Vouches(None)) as app:
        forged = await app.client.get(
            "/api/realtime/invoices", headers={"x-forwarded-access-token": "tok"}
        )
        assert forged.status_code == 403
