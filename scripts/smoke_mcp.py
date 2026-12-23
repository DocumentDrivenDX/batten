"""Serve one MCP tool call from the installed batten-mcp wheel to the official SDK client.

Usage: smoke_mcp.py DIST_DIR

A fresh environment gets only the batten, storage and batten-mcp wheels and what they require. The
official client must discover revision 2026-07-28, list the tool and call it as the person.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

WHEELS = ("novirhyza_batten", "novirhyza_batten_storage", "novirhyza_batten_mcp")
CALL = """
import asyncio

import mcp_types as types
from batten.contracts import Actor, Operation, OperationOutcome
from batten.mcp import MCP_REVISION, McpServer, parse_catalog
from mcp import Client

CATALOG = {"tools": [{
    "operation": "list_notes", "description": "List the notes you can see.",
    "schema": {"type": "object", "properties": {}, "additionalProperties": False},
}]}
calls = []


async def permitted(actor, operation):
    return True


async def invoke(ctx, call):
    calls.append(call)
    return OperationOutcome("succeeded", "inv-1", {"notes": []})


async def main():
    server = McpServer(
        parse_catalog(CATALOG), (Operation("list_notes", False),),
        application="smoke", name="smoke", version="1", permitted=permitted,
    )
    person = Actor("person-1", "local")
    client_info = types.Implementation(name="smoke-client", version="1")
    async with Client(server.sdk(lambda ctx: person, invoke), client_info=client_info) as client:
        assert client.protocol_version == MCP_REVISION, client.protocol_version
        tools = await client.list_tools()
        assert [tool.name for tool in tools.tools] == ["list_notes"], tools
        result = await client.call_tool("list_notes", {})
        assert not result.is_error and result.structured_content == {"notes": []}, result
    assert [call.actor for call in calls] == [person], calls
    print("mcp wheel OK: the official client called a tool as the person")


asyncio.run(main())
"""


def main() -> None:
    dist = Path(sys.argv[1]).resolve()
    wheels = [str(next(dist.glob(f"{name}-*.whl"))) for name in WHEELS]
    with tempfile.TemporaryDirectory() as work:
        python = Path(work) / "venv/bin/python"
        subprocess.run(
            [sys.executable, "-m", "venv", str(Path(work) / "venv")], check=True
        )
        subprocess.run([str(python), "-m", "pip", "install", "-q", *wheels], check=True)
        script = Path(work) / "call.py"
        script.write_text(CALL)
        subprocess.run([str(python), "-I", str(script)], cwd=work, check=True)


if __name__ == "__main__":
    main()
