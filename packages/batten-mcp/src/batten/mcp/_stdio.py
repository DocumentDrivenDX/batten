"""MCP over stdio (CONTRACT-039), served by the official SDK.

The process serves one person, whom the local host signed in before it started; nothing the
client sends changes who that is.
"""

from __future__ import annotations

from batten.contracts import Actor, OperationCall, OperationOutcome

from mcp.server.stdio import stdio_server

from ._server import Context, Invoke, McpServer


async def serve_stdio(server: McpServer, actor: Actor, invoke: Invoke) -> None:
    """Serve the process's own stdin and stdout until stdin closes. Nothing else may write
    to stdout."""

    def person(ctx: Context) -> Actor:
        return actor

    async def bound(ctx: Context, call: OperationCall) -> OperationOutcome:
        return await invoke(call)

    sdk = server.sdk(person, bound)
    async with stdio_server() as (reader, writer):
        await sdk.run(reader, writer, sdk.create_initialization_options())
