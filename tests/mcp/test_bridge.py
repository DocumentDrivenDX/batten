"""SD-046 slice 1a: `batten-databricks mcp-bridge` as a child process, between the official
MCP client and an `McpHttp` App behind the fake workspace's Apps proxy, with the `databricks`
shim for its two CLI calls.

The token the shim hands out belongs to a service principal that stands in for a person; the
fake offers no sign-in for a person. The proxy overwrites forwarded headers by construction,
so nothing here shows what the real Apps proxy does."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tomllib
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import trustme
import uvicorn
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.mcp import McpHttp, McpServer, parse_catalog
from batten.testing import AppsProxy, FakeWorkspace
from mcp import Client, StdioServerParameters
from mcp_support import (
    CATALOG,
    CLIENT,
    OPERATIONS,
    Frames,
    Notes,
    notes_host,
)
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

ROOT = Path(__file__).parents[2]
PRINCIPAL = "person-app-id"
MiB = 1024 * 1024


def python_path() -> str:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    paths = config["tool"]["pytest"]["ini_options"]["pythonpath"]
    return os.pathsep.join(str(ROOT / p) for p in paths)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class Seen:
    paths: list[str] = field(default_factory=list)

    def wrap(self, app: ASGIApp) -> ASGIApp:
        async def recorded(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http":
                self.paths.append(scope["path"])
            await app(scope, receive, send)

        return recorded


@dataclass
class Bridge:
    workspace: FakeWorkspace
    notes: Notes
    frames: Frames
    proxied: Seen
    reached: Seen
    proxy: AppsProxy
    apps: dict[str, tuple[str, str]]
    home: Path
    shim: Path
    ca: Path
    port: int

    def env(self, **more: str) -> dict[str, str]:
        found = self.workspace.env(shim=self.shim)
        return {
            "PATH": found["PATH"],
            "PYTHONPATH": python_path(),
            "HOME": str(self.home),
            "SSL_CERT_FILE": str(self.ca),
            "DATABRICKS_HOST": "https://stray.example.test",
            "DATABRICKS_TOKEN": "stray-token",
            **more,
        }

    def command(self, app: str = "notes") -> list[str]:
        return [
            "-m",
            "batten.hosting.databricks",
            "mcp-bridge",
            "--profile",
            "P",
            "--app",
            app,
        ]

    def parameters(self) -> StdioServerParameters:
        return StdioServerParameters(
            command=sys.executable, args=self.command(), env=self.env()
        )

    def record(self) -> list[dict[str, Any]]:
        lines = (self.shim / "databricks.record").read_text().splitlines()
        return [json.loads(line) for line in lines]

    def tokens(self) -> list[str]:
        found = list(self.workspace._state.tokens)
        assert found
        return found

    def assert_no_token(self, *seen: bytes | str) -> None:
        """Fails when any token the workspace issued is in what the bridge showed or sent
        on: its streams, its errors, and the argument list and environment of each CLI
        child it started."""
        shown = [x.decode() if isinstance(x, bytes) else x for x in seen]
        for entry in self.record():
            shown.append(json.dumps(entry["argv"]))
            shown.append(json.dumps(entry["environ"]))
        for token in self.tokens():
            for text in shown:
                assert token not in text

    async def exchange(
        self, message: dict[str, Any] | None
    ) -> tuple[int | None, bytes, bytes]:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            *self.command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.env(),
        )
        assert child.stdin is not None and child.stdout is not None
        answer = b""
        if message is not None:
            child.stdin.write(json.dumps(message).encode() + b"\n")
            await child.stdin.drain()
            answer = await asyncio.wait_for(child.stdout.readline(), 60)
        child.stdin.close()
        out, err = await asyncio.wait_for(child.communicate(), 60)
        return child.returncode, answer + out, err


def person(request: Request) -> Actor | None:
    email = request.headers.get("x-forwarded-email", "")
    return Actor(email, f"token-{email}") if email else None


def certificate(tmp_path: Path) -> tuple[trustme.CA, Path, Path]:
    authority = trustme.CA()
    issued = authority.issue_cert("127.0.0.1")
    key_file, cert_file = tmp_path / "key.pem", tmp_path / "cert.pem"
    issued.private_key_pem.write_to_path(str(key_file))
    issued.cert_chain_pems[0].write_to_path(str(cert_file))
    return authority, key_file, cert_file


@asynccontextmanager
async def serve(
    tmp_path: Path,
    *,
    unsigned: Any = "401",
    inner: Callable[[ASGIApp], ASGIApp] | None = None,
    max_bytes: int = 4096,
    through: Callable[[OperationCall], OperationOutcome] | None = None,
) -> AsyncGenerator[Bridge]:
    notes, frames = Notes(), Frames()
    host = await notes_host(notes, frames, [PRINCIPAL])
    port = free_port()
    origin = f"https://127.0.0.1:{port}"

    async def invoke(request: Request, call: OperationCall) -> OperationOutcome:
        if through is not None:
            return through(call)
        return await host.invoke_scoped(call)

    async def permitted(actor: Actor, operation: str) -> bool:
        return actor.subject == PRINCIPAL

    server = McpServer(
        parse_catalog(CATALOG),
        OPERATIONS,
        application="notes",
        name="notes-mcp",
        version="0.1.0",
        permitted=permitted,
        max_result_bytes=max_bytes,
    )
    mcp = McpHttp(
        server,
        person,
        invoke,
        hosts=(f"127.0.0.1:{port}",),
        origins=(origin,),
        max_body_bytes=max_bytes,
    )
    reached = Seen()
    proxied = Seen()
    app: ASGIApp = reached.wrap(mcp)
    if inner is not None:
        app = inner(app)
    authority, key_file, cert_file = certificate(tmp_path)
    apps: dict[str, tuple[str, str]] = {}
    workspace = FakeWorkspace(apps=apps)
    workspace.add_principal(PRINCIPAL)
    with workspace:
        apps["notes"] = (origin, "maker@example.test")
        gate = AppsProxy(app, workspace, unsigned=unsigned)
        proxy = proxied.wrap(gate)
        config = uvicorn.Config(
            proxy,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            ssl_keyfile=str(key_file),
            ssl_certfile=str(cert_file),
        )
        running = uvicorn.Server(config)
        bundle = tmp_path / "bundle.pem"
        bundle.write_text(
            workspace.ca_file.read_text() + authority.cert_pem.bytes().decode()
        )
        home = tmp_path / "home"
        home.mkdir()
        async with mcp.running():
            task = asyncio.create_task(running.serve())
            try:
                while not running.started:
                    await asyncio.sleep(0.01)
                yield Bridge(
                    workspace,
                    notes,
                    frames,
                    proxied,
                    reached,
                    gate,
                    apps,
                    home,
                    tmp_path / "bin",
                    bundle,
                    port,
                )
            finally:
                running.should_exit = True
                await task
                await host.aclose()


LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


async def test_a_person_lists_and_calls_through_the_bridge_behind_the_proxy(
    tmp_path: Path,
) -> None:
    async with serve(tmp_path) as bridge:
        bridge.notes.add(PRINCIPAL, "Fabricated note")
        async with Client(bridge.parameters(), client_info=CLIENT) as client:
            tools = [t.name for t in (await client.list_tools()).tools]
            listed = await client.call_tool("list_notes", {})
    assert tools == ["list_notes", "read_note", "draft_note"]
    assert listed.structured_content is not None
    assert [r["title"] for r in listed.structured_content["rows"]] == [
        "Fabricated note"
    ]
    assert {f.subject for f in bridge.frames.items} == {PRINCIPAL}
    assert {f.via for f in bridge.frames.items} == {"mcp"}
    assert {f.client for f in bridge.frames.items} == {CLIENT.name}


async def test_a_12_mib_request_and_a_12_mib_result_pass_unchanged(
    tmp_path: Path,
) -> None:
    title = "x" * (12 * MiB)
    kept: list[object] = []

    def keep(call: OperationCall) -> OperationOutcome:
        if call.operation == "draft_note":
            kept.append(call.inputs["title"])
            return OperationOutcome("succeeded", "", {"id": "one"})
        return OperationOutcome("succeeded", "", {"row": {"title": kept[0]}})

    async with serve(tmp_path, max_bytes=16 * MiB, through=keep) as bridge:
        async with Client(bridge.parameters(), client_info=CLIENT) as client:
            drafted = await client.call_tool("draft_note", {"title": title})
            read = await client.call_tool("read_note", {"id": "one"})
    assert drafted.is_error is False
    assert kept == [title]
    assert read.structured_content is not None
    assert read.structured_content["row"]["title"] == title


async def test_the_bridge_names_the_app_and_its_creator_and_keeps_the_token_to_itself(
    tmp_path: Path,
) -> None:
    async with serve(tmp_path) as bridge:
        code, out, err = await bridge.exchange(None)
        assert [r["argv"][:2] for r in bridge.record()] == [
            ["apps", "get"],
            ["auth", "token"],
        ]
    assert code == 0
    assert b"App notes, created by maker@example.test" in err
    bridge.assert_no_token(out, err)


async def test_the_token_check_fails_when_a_token_is_shown(tmp_path: Path) -> None:
    async with serve(tmp_path) as bridge:
        await bridge.exchange(LIST)
        with pytest.raises(AssertionError):
            bridge.assert_no_token("error: " + bridge.tokens()[0])


async def test_no_token_reaches_a_stream_an_error_an_argument_or_a_child_environment(
    tmp_path: Path,
) -> None:
    async with serve(tmp_path) as bridge:
        _, answered, err = await bridge.exchange(LIST)
        assert json.loads(answered)["id"] == 1
        bridge.assert_no_token(answered, err)
        bridge.proxy.refusing = True
        _, refused, err_refused = await bridge.exchange(LIST)
        assert b"sign-in needed" in refused
        bridge.assert_no_token(refused, err_refused)


async def test_neither_cli_call_sees_a_databricks_variable_or_writes_under_home(
    tmp_path: Path,
) -> None:
    async with serve(tmp_path) as bridge:
        async with Client(bridge.parameters(), client_info=CLIENT) as client:
            await client.list_tools()
        records = bridge.record()
        plain = bridge.shim / "databricks.json"
        assert plain.exists()
    commands = [tuple(r["argv"][:2]) for r in records]
    assert ("apps", "get") in commands and ("auth", "token") in commands
    for entry in records:
        assert not [k for k in entry["environ"] if k.startswith("DATABRICKS_")]
        assert "--profile" in entry["argv"] and "P" in entry["argv"]
    assert list(bridge.home.iterdir()) == []


@pytest.mark.parametrize("which", ["unknown app", "origin with a path", "signed out"])
async def test_a_refusal_at_start_ends_the_bridge_with_its_stated_error(
    tmp_path: Path, which: str
) -> None:
    async with serve(tmp_path) as bridge:
        if which == "origin with a path":
            bridge.apps["notes"] = ("https://127.0.0.1:1/x", "m")
        environment = bridge.env()
        if which == "signed out":
            settings = bridge.shim / "databricks.json"
            data = json.loads(settings.read_text())
            data["client_secret"] = "wrong"
            settings.write_text(json.dumps(data))
        command = bridge.command("missing" if which == "unknown app" else "notes")
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )
        _, err = await asyncio.wait_for(child.communicate(), 60)
    assert child.returncode == 2
    assert b"mcp-bridge refused" in err
    assert b"databricks auth login --profile P" in err
    assert b"stray-token" not in err


@pytest.mark.parametrize("unsigned", ["401", "redirect", "307"])
async def test_an_expired_token_is_fetched_again_once_and_the_call_succeeds(
    tmp_path: Path, unsigned: str
) -> None:
    async with serve(tmp_path, unsigned=unsigned) as bridge:
        async with Client(bridge.parameters(), client_info=CLIENT) as client:
            await client.list_tools()
            before = [r["argv"][:2] for r in bridge.record()].count(["auth", "token"])
            bridge.workspace.advance(7200)
            listed = await client.call_tool("list_notes", {})
        after = [r["argv"][:2] for r in bridge.record()].count(["auth", "token"])
    assert listed.is_error is False
    assert after == before + 1


@pytest.mark.parametrize("unsigned", ["401", "redirect", "307"])
async def test_a_second_refusal_ends_in_sign_in_needed_and_no_redirect_is_followed(
    tmp_path: Path, unsigned: str
) -> None:
    async with serve(tmp_path, unsigned=unsigned) as bridge:
        bridge.proxy.refusing = True
        code, out, err = await bridge.exchange(LIST)
        proxied = len(bridge.proxied.paths)
    reply = json.loads(out)
    assert reply["id"] == 1
    assert reply["error"]["message"] == (
        "sign-in needed: databricks auth login --profile P (App notes)"
    )
    assert proxied == 2
    assert bridge.reached.paths == []
    assert code == 0


def refusing(
    status: int, body: dict[str, Any] | str, kind: str = "application/json"
) -> Callable[[ASGIApp], ASGIApp]:
    def build(app: ASGIApp) -> ASGIApp:
        async def answer(scope: Scope, receive: Receive, send: Send) -> None:
            content = json.dumps(body) if isinstance(body, dict) else body
            await Response(content, status_code=status, media_type=kind)(
                scope, receive, send
            )

        return answer

    return build


@pytest.mark.parametrize(
    ("status", "body", "kind", "expected"),
    [
        (
            403,
            {"status": "denied", "code": "denied"},
            "application/json",
            "the App answered 403 (denied)",
        ),
        (413, "too large", "text/plain", "the App answered 413"),
        (
            404,
            "gone",
            "text/plain",
            "the App answered 404; restart the bridge if the App moved",
        ),
        (200, "<html></html>", "text/html", "the App answered 200 with no JSON"),
    ],
)
async def test_an_answer_that_is_not_a_success_becomes_a_json_rpc_error(
    tmp_path: Path, status: int, body: Any, kind: str, expected: str
) -> None:
    async with serve(tmp_path, inner=refusing(status, body, kind)) as bridge:
        _, out, _ = await bridge.exchange(LIST)
    reply = json.loads(out)
    assert reply["id"] == 1
    assert reply["error"]["message"] == expected


async def test_a_json_rpc_error_from_the_server_passes_through(tmp_path: Path) -> None:
    error = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "mine"}}
    async with serve(tmp_path, inner=refusing(400, error)) as bridge:
        _, out, _ = await bridge.exchange(LIST)
    reply = json.loads(out)
    assert reply["id"] == 1 and reply["error"] == error["error"]
