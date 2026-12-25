from __future__ import annotations

from batten.contracts import Actor, OperationCall, OperationOutcome

from mcp.server.stdio import stdio_server

from ._server import Context, Invoke, McpServer


async def serve_stdio(server: McpServer, actor: Actor, invoke: Invoke) -> None:
    def person(ctx: Context) -> Actor:
        return actor

    async def bound(ctx: Context, call: OperationCall) -> OperationOutcome:
        return await invoke(call)

    sdk = server.sdk(person, bound)
    async with stdio_server() as (reader, writer):
        await sdk.run(reader, writer, sdk.create_initialization_options())
