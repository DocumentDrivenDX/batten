"""CONTRACT-039 streamable HTTP: the official MCP client over the SDK's stateless transport,
in process through ASGI and over a real socket, with a real Host behind it.

The person comes from a header the test's own gate stands in for; on a host it is the gate's
resolved identity (`request.state.actor` on the embedded Databricks host)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx2
import uvicorn
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.mcp import MCP_REVISION, McpHttp
from batten.runtime import Host
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_support import CLIENT, Frames, Notes, People, notes_host, notes_server
from starlette.requests import Request

HOST = "notes.example.test"
ORIGIN = f"https://{HOST}"
ACCEPT = {"accept": "application/json, text/event-stream"}


def person(request: Request) -> Actor | None:
    value = request.headers.get("authorization", "")
    subject = value.removeprefix("Bearer ") if value.startswith("Bearer ") else ""
    return Actor(subject, f"token-{subject}") if subject else None


@dataclass
class Served:
    app: McpHttp
    host: Host

    def http(self, who: str | None = "alex") -> httpx2.AsyncClient:
        headers = {"authorization": f"Bearer {who}"} if who else {}
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app),
            base_url=f"http://{HOST}",
            headers=headers,
        )

    def client(self, who: str = "alex") -> Client:
        transport = streamable_http_client(
            f"http://{HOST}/mcp", http_client=self.http(who)
        )
        return Client(transport, client_info=CLIENT)


@asynccontextmanager
async def served(
    notes: Notes, frames: Frames, people: list[str], hosts: tuple[str, ...] = (HOST,)
) -> AsyncGenerator[Served]:
    host = await notes_host(notes, frames, people)

    async def invoke(request: Request, call: OperationCall) -> OperationOutcome:
        return await host.invoke_scoped(call)

    app = McpHttp(
        notes_server(People(people).check),
        person,
        invoke,
        hosts=hosts,
        origins=(ORIGIN,),
        max_body_bytes=4096,
    )
    try:
        async with app.running():
            yield Served(app, host)
    finally:
        await host.aclose()


async def test_the_official_client_lists_and_calls_as_the_signed_in_person() -> None:
    notes, frames = Notes(), Frames()
    row = notes.add("alex", "Fabricated note")
    async with served(notes, frames, ["alex"]) as s, s.client() as client:
        assert client.protocol_version == MCP_REVISION
        tools = [t.name for t in (await client.list_tools()).tools]
        result = await client.call_tool("read_note", {"id": row["id"]})
    assert tools == ["list_notes", "read_note", "draft_note"]
    assert result.structured_content == {"row": row}
    assert notes.calls[-1].actor == Actor("alex", "token-alex")
    assert {(f.subject, f.via, f.client) for f in frames.of("read_note")} == {
        ("alex", "mcp", "fabricated-client")
    }


async def test_a_person_the_host_does_not_admit_is_offered_nothing() -> None:
    async with served(Notes(), Frames(), ["alex"]) as s, s.client("casey") as client:
        assert (await client.list_tools()).tools == []


async def raw(s: Served, body: object, who: str | None = "alex", **headers: str):
    async with s.http(who) as http:
        return await http.post("/mcp", json=body, headers={**ACCEPT, **headers})


LEGACY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "old", "version": "1"},
    },
}
DISCOVER = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "server/discover",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": MCP_REVISION,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    },
}


async def test_transport_refusals() -> None:
    current = {"mcp-protocol-version": MCP_REVISION, "mcp-method": "server/discover"}
    async with served(Notes(), Frames(), ["alex"]) as s:
        discovered = await raw(s, DISCOVER, **current)
        anonymous = await raw(s, DISCOVER, None, **current)
        foreign = await raw(
            s, DISCOVER, origin="https://elsewhere.example.test", **current
        )
        allowed = await raw(s, DISCOVER, origin=ORIGIN, **current)
        legacy = await raw(s, LEGACY)
        large = await raw(s, {**DISCOVER, "pad": "x" * 8192}, **current)
        async with s.http() as http:
            stream = await http.get("/mcp", headers=ACCEPT)
            kind = await http.post(
                "/mcp", content=b"{}", headers={**ACCEPT, "content-type": "text/plain"}
            )
    assert discovered.status_code == 200
    assert discovered.json()["result"]["supportedVersions"] == [MCP_REVISION]
    assert "mcp-session-id" not in discovered.headers
    assert "access-control-allow-origin" not in discovered.headers
    assert anonymous.status_code == 401
    assert foreign.status_code == 403
    assert allowed.status_code == 200
    assert "access-control-allow-origin" not in allowed.headers
    assert legacy.json()["error"]["code"] == -32022
    assert large.status_code == 413
    assert stream.status_code == 405
    assert kind.status_code in {400, 415}


async def test_a_host_header_it_does_not_answer_is_refused() -> None:
    async with served(Notes(), Frames(), ["alex"], hosts=("other.example.test",)) as s:
        reply = await raw(
            s,
            DISCOVER,
            **{"mcp-protocol-version": MCP_REVISION, "mcp-method": "server/discover"},
        )
    assert reply.status_code == 421


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def test_the_official_client_over_a_real_socket() -> None:
    notes, frames = Notes(), Frames()
    notes.add("alex", "Fabricated note")
    port = free_port()
    async with served(notes, frames, ["alex"], hosts=(f"127.0.0.1:{port}",)) as s:
        config = uvicorn.Config(s.app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve())
        try:
            while not server.started:
                await asyncio.sleep(0.01)
            http = httpx2.AsyncClient(headers={"authorization": "Bearer alex"})
            transport = streamable_http_client(
                f"http://127.0.0.1:{port}/mcp", http_client=http
            )
            async with Client(transport, client_info=CLIENT) as client:
                result = await client.call_tool("list_notes", {})
        finally:
            server.should_exit = True
            await task
    assert result.is_error is False
    assert result.structured_content is not None
    assert [r["title"] for r in result.structured_content["rows"]] == [
        "Fabricated note"
    ]
