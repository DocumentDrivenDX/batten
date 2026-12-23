"""Batten's side of an MCP server (CONTRACT-039): who is offered which tool, and how a tool
call becomes one `Host.invoke` as the signed-in person.

The official MCP SDK serves the protocol, revision 2026-07-28 only. Every call runs inside
`surfaced("mcp", <client name>)`, so each frame the host writes says it came through MCP.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

import mcp_types as types
from batten.contracts import (
    Actor,
    Operation,
    OperationCall,
    OperationOutcome,
    surfaced,
)
from batten.model import schema_valid
from mcp_types.jsonrpc import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    UNSUPPORTED_PROTOCOL_VERSION,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import MCPError

from ._catalog import McpTool, ToolCatalog, check_catalog

MCP_REVISION = "2026-07-28"
BATTEN_MCP_NAMESPACE = uuid.UUID("04254c54-58f0-48ec-a318-0e85eb0f5eb4")
KEY_META = "batten/idempotency-key"
CLIENT_META = "io.modelcontextprotocol/clientInfo"
REFUSALS = frozenset({"denied", "invalid", "not_found", "precondition_failed"})
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,31}")
MAX_KEY = 128

Invoke = Callable[[OperationCall], Awaitable[OperationOutcome]]
Permitted = Callable[[Actor, str], Awaitable[bool]]
Context = ServerRequestContext[Any, Any]
PersonOf = Callable[[Context], Actor | None]
InvokeFor = Callable[[Context, OperationCall], Awaitable[OperationOutcome]]


def mcp_key(application: str, subject: str, client_key: str) -> str:
    """The host idempotency key for a client's key: scoped to the application and the person,
    so no client can reach another person's or another surface's recorded outcome."""
    name = f"{application}\nmcp\n{subject}\n{client_key}"
    return uuid.uuid5(BATTEN_MCP_NAMESPACE, name).hex


def client_name(meta: Mapping[str, Any] | None) -> str | None:
    """The name a client declared for itself in a request's `_meta`; its own word."""
    info = (meta or {}).get(CLIENT_META)
    name = info.get("name") if isinstance(info, Mapping) else None
    return name if isinstance(name, str) else None


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _text(text: str, *, error: bool, structured: Any = None) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=structured,
        is_error=error,
    )


async def _current_revision_only(ctx: Context, call_next: CallNext) -> HandlerResult:
    if ctx.protocol_version not in MODERN_PROTOCOL_VERSIONS:
        raise MCPError(
            UNSUPPORTED_PROTOCOL_VERSION,
            f"this server speaks MCP {MCP_REVISION} only",
            {"supported": list(MODERN_PROTOCOL_VERSIONS)},
        )
    return await call_next(ctx)


class McpServer:
    """One catalog of declared operations, offered as MCP tools.

    `permitted` is the host's own check of whether a person may call an operation
    (`Identity.check`); `tools` offers a person only the tools it allows. `sdk` builds the SDK
    server a transport runs; the transport says who the person is."""

    def __init__(
        self,
        catalog: ToolCatalog,
        operations: Sequence[Operation],
        *,
        application: str,
        name: str,
        version: str,
        permitted: Permitted,
        max_result_bytes: int = 1_048_576,
    ) -> None:
        check_catalog(catalog, operations)
        if NAME.fullmatch(name) is None or VERSION.fullmatch(version) is None:
            raise ValueError("invalid server name or version")
        if max_result_bytes < 1:
            raise ValueError("explicit result bound required")
        self.catalog, self.application = catalog, application
        self.name, self.version = name, version
        self._max_result = max_result_bytes
        self._operations = {op.id: op for op in operations}
        self._permitted = permitted

    def _definition(self, tool: McpTool) -> types.Tool:
        """A tool that changes data is destructive and not idempotent unless its author says
        otherwise, as MCP's own defaults have it."""
        mutation = self._operations[tool.entry.operation].mutation
        annotations = types.ToolAnnotations(
            read_only_hint=not mutation,
            destructive_hint=(True if tool.destructive is None else tool.destructive)
            if mutation
            else None,
            idempotent_hint=bool(tool.idempotent) if mutation else None,
            open_world_hint=False,
        )
        return types.Tool(
            name=tool.name,
            title=tool.title,
            description=tool.entry.description,
            input_schema=json.loads(json.dumps(dict(tool.entry.schema))),
            annotations=annotations,
        )

    async def tools(self, actor: Actor) -> list[types.Tool]:
        """The tools `actor` may call. A check that fails hides the tool."""

        async def allowed(tool: McpTool) -> bool:
            try:
                return await self._permitted(actor, tool.entry.operation) is True
            except Exception:
                return False

        kept = await asyncio.gather(*(allowed(t) for t in self.catalog.tools))
        return [
            self._definition(tool)
            for tool, keep in zip(self.catalog.tools, kept, strict=True)
            if keep
        ]

    async def call(
        self,
        actor: Actor,
        name: str,
        arguments: object,
        meta: Mapping[str, Any] | None,
        invoke: Invoke,
    ) -> types.CallToolResult:
        """One tool call as `actor`. An unknown tool is a protocol error; everything else is a
        tool result."""
        tool = self.catalog.tool(name)
        if tool is None:
            raise MCPError(INVALID_PARAMS, "unknown tool")
        if not isinstance(arguments, dict) or not schema_valid(
            arguments, tool.entry.schema
        ):
            return _text("invalid_arguments", error=True)
        client_key = (meta or {}).get(KEY_META)
        if client_key is not None and (
            not isinstance(client_key, str)
            or not 1 <= len(client_key) <= MAX_KEY
            or not client_key.isprintable()
        ):
            return _text("invalid_key", error=True)
        operation = self._operations[tool.entry.operation]
        key = None
        if operation.mutation:
            key = (
                mcp_key(self.application, actor.subject, client_key)
                if client_key is not None
                else uuid.uuid4().hex
            )
        call = OperationCall(operation.id, arguments, actor, key)
        try:
            with surfaced("mcp", client_name(meta)):
                outcome = await invoke(call)
        except Exception:
            status = "uncertain" if operation.mutation else "unavailable"
            outcome = OperationOutcome(status, key or "", {}, None)
        return self._outcome(outcome)

    def _outcome(self, outcome: OperationOutcome) -> types.CallToolResult:
        if outcome.status == "succeeded":
            value = _plain(outcome.result)
            text = json.dumps(value, sort_keys=True, separators=(",", ":"))
            if len(text.encode()) > self._max_result:
                return _text("result_too_large", error=True)
            return _text(text, error=False, structured=value)
        if outcome.status in REFUSALS:
            code = outcome.code or outcome.status
            structured = {"status": outcome.status, "code": code}
            return _text(f"{outcome.status}: {code}", error=True, structured=structured)
        if outcome.status == "uncertain":
            return _text("uncertain", error=True)
        return _text("unavailable", error=True)

    def sdk(self, person: PersonOf, invoke: InvokeFor) -> Server[Any]:
        """The SDK server for one transport. `person` reads who sent a request; a request with
        no person is refused before anything else happens."""

        def signed_in(ctx: Context) -> Actor:
            actor = person(ctx)
            if actor is None:
                raise MCPError(INVALID_REQUEST, "sign-in required")
            return actor

        async def list_tools(
            ctx: Context, params: types.PaginatedRequestParams | None
        ) -> types.ListToolsResult:
            return types.ListToolsResult(tools=await self.tools(signed_in(ctx)))

        async def call_tool(
            ctx: Context, params: types.CallToolRequestParams
        ) -> types.CallToolResult:
            actor = signed_in(ctx)

            async def bound(call: OperationCall) -> OperationOutcome:
                return await invoke(ctx, call)

            return await self.call(
                actor, params.name, params.arguments or {}, ctx.meta, bound
            )

        server: Server[Any] = Server(
            self.name,
            version=self.version,
            instructions=self.catalog.instructions,
            on_list_tools=list_tools,
            on_call_tool=call_tool,
        )
        server.middleware.insert(0, _current_revision_only)
        return server
