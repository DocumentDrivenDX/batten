"""CONTRACT-033 HTTP on the real approval desk: Tether's API behind the local host's gate.

Driven as raw ASGI in the test's own event loop (Tether binds its loop). A turn is answered
and its entries replay from `/events`; another person's session is not found; an actor change
and an unauthenticated request are refused."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from collections.abc import AsyncGenerator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from agent_support import Frames, binding
from approval_desk.agent import FACTS, MODEL_SETTINGS, SETTINGS
from approval_desk.cli import application
from batten.agent import parse_agents
from batten.capabilities import ModelBindingConfig
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.model import AliasBinding, Budget, parse_aliases
from batten.tether import (
    AgentRuntime,
    HostAuthenticator,
    TetherBackend,
    declared_grants,
    mount_api,
)
from starlette.requests import Request
from tether.client import ModelResponse
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
BASE = "/apps/approval-desk"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def http_scope(method: str, path: str, headers: Mapping[str, str]) -> dict[str, Any]:
    path, _, query = path.partition("?")
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 80),
    }


class Exchange:
    """One request: delivers the body once, collects the response, stops a stream early."""

    def __init__(self, body: bytes, stream_until: bytes | None) -> None:
        self.body, self.until = body, stream_until
        self.status, self.chunks, self.cookie = 0, bytearray(), ""
        self.done, self.delivered = asyncio.Event(), False

    async def receive(self) -> dict[str, Any]:
        if not self.delivered:
            self.delivered = True
            return {"type": "http.request", "body": self.body, "more_body": False}
        await self.done.wait()
        return {"type": "http.disconnect"}

    async def send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            for key, value in message.get("headers", []):
                if key == b"set-cookie" and value.startswith(b"batten_local="):
                    self.cookie = value.decode().split(";", 1)[0]
            return
        self.chunks.extend(message.get("body", b""))
        reached = self.until is not None and self.until in self.chunks
        if reached or not message.get("more_body"):
            self.done.set()


class Client:
    """A minimal same-loop ASGI client that keeps the local session cookie."""

    def __init__(self, app: Any, origin: str) -> None:
        self.app, self.origin, self.cookie = app, origin, ""

    async def send(
        self,
        method: str,
        path: str,
        body: object = None,
        headers: Mapping[str, str] | None = None,
        *,
        stream_until: bytes | None = None,
    ) -> tuple[int, bytes]:
        sent = {
            "host": self.origin.removeprefix("http://"),
            "origin": self.origin,
            "content-type": "application/json",
            **({"cookie": self.cookie} if self.cookie else {}),
            **(headers or {}),
        }
        exchange = Exchange(
            b"" if body is None else json.dumps(body).encode(), stream_until
        )
        task = asyncio.create_task(
            self.app(http_scope(method, path, sent), exchange.receive, exchange.send)
        )
        await asyncio.wait_for(exchange.done.wait(), 20)
        if stream_until is not None:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self.cookie = exchange.cookie or self.cookie
        return exchange.status, bytes(exchange.chunks)

    async def json(
        self, method: str, path: str, body: object = None, **kw: Any
    ) -> tuple[int, Any]:
        status, raw = await self.send(method, path, body, **kw)
        return status, json.loads(raw) if raw else None


@pytest.fixture
async def desk(
    tmp_path: Path,
) -> AsyncGenerator[tuple[LocalRuntime, ScriptedModel, Frames]]:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    port = free_port()
    settings = LocalSettings(tmp_path / "data", port, 4, 60.0, 65536, 16, 600.0)
    model = ScriptedModel([
        ModelResponse(content="Nothing waits for you.", finish_reason="stop"),
    ])
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model", TetherBackend(model), Budget(10**6)
        )
    })
    definition = replace(
        application(MODEL, assets),
        capability_settings={"model": MODEL_SETTINGS, "agents": SETTINGS},
        models=models,
    )
    local = LocalRuntime(definition, settings)
    await local.initialize()
    await local.open()
    frames = Frames()
    aliases = parse_aliases(MODEL_SETTINGS)
    origin = f"http://127.0.0.1:{port}"
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        runtime = await AgentRuntime.open(
            host=local.host,
            application=local.application.artifact.id,
            operations=local.application.operations,
            settings=SETTINGS,
            model=models,
            aliases=aliases,
            capture=frames,
            binding=binding(),
            guard=local.capabilities.permissions.operation_guard
            or declared_grants(parse_agents(SETTINGS), aliases),
            facts=FACTS,
        )
        identities = local.identities

        def resolve(request: Request) -> Any:
            return identities.resolve(request.cookies.get("batten_local"))

        local.mount(mount_api(runtime, HostAuthenticator(resolve), origin=origin))
        try:
            yield local, model, frames
        finally:
            await runtime.aclose()
    finally:
        await local.aclose()


async def login(app: Any, origin: str, subject: str) -> Client:
    client = Client(app, origin)
    status, _ = await client.json(
        "POST", f"{BASE}/api/local-session", {"actor": subject}
    )
    assert status == 200 and client.cookie
    return client


async def test_a_session_turn_and_replay_through_the_mounted_api(
    desk: tuple[LocalRuntime, ScriptedModel, Frames],
) -> None:
    local, model, frames = desk
    app, origin = local.asgi(), f"http://127.0.0.1:{local.settings.port}"
    api = f"{BASE}/api/agent"
    blake = await login(app, origin, "blake")

    status, created = await blake.json(
        "POST",
        f"{api}/sessions",
        {"request_id": "fabricated-create", "spec": "desk-assistant"},
    )
    assert status == 201, created
    session = created["id"]
    status, accepted = await blake.json(
        "POST",
        f"{api}/sessions/{session}/turns",
        {"request_id": "t1", "text": "What waits?"},
    )
    assert status == 202, accepted
    result = None
    deadline = asyncio.get_running_loop().time() + 60  # past the 20 s fact budget
    while asyncio.get_running_loop().time() < deadline:
        status, result = await blake.json("GET", accepted["result_url"])
        if result is not None:
            break
        await asyncio.sleep(0.05)
    assert result is not None and result["stop_reason"] == "final", frames.items
    assert result["messages"][-1]["content"] == "Nothing waits for you."
    assert {t.name for t in model.requests[0].tools} == {"list", "get"}

    status, replay = await blake.send(
        "GET", f"{api}/events?session_id={session}&since=0", stream_until=b"\n\n"
    )
    assert status == 200 and b"event:" in replay

    alex = await login(app, origin, "alex")
    status, _ = await alex.json("GET", f"{api}/sessions/{session}")
    assert status == 404

    status, refused = await blake.json(
        "GET", f"{api}/sessions/{session}", headers={"x-batten-actor": "alex"}
    )
    assert status == 409 and refused["code"] == "actor_changed"

    anonymous = Client(app, origin)
    status, _ = await anonymous.json("GET", f"{api}/sessions")
    assert status == 401
    assert any(f[1] == "agent:turn:desk-assistant" for f in frames.items)
