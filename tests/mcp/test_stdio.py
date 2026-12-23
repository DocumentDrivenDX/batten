"""CONTRACT-039 stdio: the official MCP client starts a child process and speaks to it over
real pipes."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tomllib
from pathlib import Path

from batten.mcp import MCP_REVISION
from mcp import Client, StdioServerParameters
from mcp_support import CLIENT

HERE = Path(__file__).parent
ROOT = HERE.parents[1]


def child_env() -> dict[str, str]:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    paths = config["tool"]["pytest"]["ini_options"]["pythonpath"]
    return {"PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in paths)}


def parameters(subject: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=[str(HERE / "mcp_stdio_process.py"), subject],
        env=child_env(),
    )


async def test_the_official_client_serves_a_person_over_stdio() -> None:
    async with Client(parameters("alex"), client_info=CLIENT) as client:
        assert client.protocol_version == MCP_REVISION
        tools = [t.name for t in (await client.list_tools()).tools]
        listed = await client.call_tool("list_notes", {})
        denied = await client.call_tool("read_note", {"id": "nope"})
    assert tools == ["list_notes", "read_note", "draft_note"]
    assert listed.is_error is False and listed.structured_content is not None
    assert [r["title"] for r in listed.structured_content["rows"]] == [
        "Fabricated note"
    ]
    assert denied.is_error is True
    assert denied.structured_content == {"status": "denied", "code": "DENIED"}


async def test_a_child_marks_its_frames_and_refuses_an_older_revision() -> None:
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        str(HERE / "mcp_stdio_process.py"),
        "alex",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=child_env(),
    )
    assert child.stdin is not None and child.stdout is not None
    meta = {
        "io.modelcontextprotocol/protocolVersion": MCP_REVISION,
        "io.modelcontextprotocol/clientInfo": {
            "name": "fabricated-client",
            "version": "1",
        },
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "list_notes", "arguments": {}, "_meta": meta},
        },
    ]
    child.stdin.write(b"".join(json.dumps(m).encode() + b"\n" for m in messages))
    await child.stdin.drain()
    reply = json.loads(await asyncio.wait_for(child.stdout.readline(), 30))
    child.stdin.close()
    _, errors = await asyncio.wait_for(child.communicate(), 30)
    assert reply["id"] == 1 and reply["result"]["isError"] is False, reply
    frames = [
        json.loads(line)
        for line in errors.decode().splitlines()
        if line.startswith("{")
    ]
    called = [f for f in frames if f["operation"] == "list_notes"]
    assert called and {(f["subject"], f["via"], f["client"]) for f in called} == {
        ("alex", "mcp", "fabricated-client")
    }

    old = await asyncio.create_subprocess_exec(
        sys.executable,
        str(HERE / "mcp_stdio_process.py"),
        "alex",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=child_env(),
    )
    assert old.stdin is not None and old.stdout is not None
    legacy = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "old", "version": "1"},
        },
    }
    old.stdin.write(json.dumps(legacy).encode() + b"\n")
    await old.stdin.drain()
    refused = json.loads(await asyncio.wait_for(old.stdout.readline(), 30))
    old.stdin.close()
    await asyncio.wait_for(old.wait(), 30)
    assert refused["error"]["code"] == -32022
