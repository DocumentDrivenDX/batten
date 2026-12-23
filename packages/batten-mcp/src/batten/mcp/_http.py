"""MCP over streamable HTTP (CONTRACT-039), served stateless by the official SDK.

The host's own gate signs the person in before a request arrives here; `person` reads who that
is, for every request. There are no MCP sessions: each POST stands alone and is answered with
one JSON body.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from typing import Any

from batten.contracts import Actor, OperationCall, OperationOutcome
from mcp_types.jsonrpc import INVALID_REQUEST
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

from ._server import Context, McpServer

Person = Callable[[Request], Actor | None]
RequestInvoke = Callable[[Request, OperationCall], Awaitable[OperationOutcome]]


class McpHttp:
    """An ASGI app to mount where the application serves MCP (for example `/mcp`), behind the
    host's gate. `hosts` are the `Host` header values it answers; `origins` the browser
    origins it lets call. Run it inside `running()`, from the application's lifespan."""

    def __init__(
        self,
        server: McpServer,
        person: Person,
        invoke: RequestInvoke,
        *,
        hosts: Collection[str],
        origins: Collection[str] = (),
        max_body_bytes: int = 1_048_576,
    ) -> None:
        if not hosts or max_body_bytes < 1:
            raise ValueError("explicit hosts and body bound required")
        self._person = person

        def from_context(ctx: Context) -> Actor | None:
            request = ctx.request
            return person(request) if isinstance(request, Request) else None

        async def bound(ctx: Context, call: OperationCall) -> OperationOutcome:
            request = ctx.request
            if not isinstance(request, Request):
                raise RuntimeError("no HTTP request")
            return await invoke(request, call)

        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(hosts),
            allowed_origins=list(origins),
        )
        self._manager = StreamableHTTPSessionManager(
            app=server.sdk(from_context, bound),
            stateless=True,
            json_response=True,
            security_settings=security,
            max_request_body_size=max_body_bytes,
        )

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        async with self._manager.run():
            yield

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        if self._person(Request(scope)) is None:
            body: dict[str, Any] = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": INVALID_REQUEST, "message": "sign-in required"},
            }
            await JSONResponse(body, status_code=401)(scope, receive, send)
            return
        await self._manager.handle_request(scope, receive, send)
