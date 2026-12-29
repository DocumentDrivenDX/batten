from __future__ import annotations

import asyncio
import contextlib
import json
import ssl
import sys
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
from mcp_types.jsonrpc import INTERNAL_ERROR

from mcp.client.streamable_http import streamable_http_client
from mcp.server.stdio import stdio_server
from mcp.shared.inbound import (
    MCP_METHOD_HEADER,
    MCP_NAME_HEADER,
    MCP_PROTOCOL_VERSION_HEADER,
    NAME_BEARING_METHODS,
    encode_header_value,
    mcp_param_headers,
    x_mcp_header_map,
)
from mcp.shared.message import ClientMessageMetadata, SessionMessage

Headers = Callable[[], Mapping[str, str]]
Refresh = Callable[[], None]

CONNECT_SECONDS = 30.0
WRITE_SECONDS = 300.0
CALL_SECONDS = 900.0


def _error(request: httpx2.Request, status: int, message: str) -> httpx2.Response:
    body = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": INTERNAL_ERROR, "message": message},
    }
    return httpx2.Response(
        status,
        headers={"content-type": "application/json"},
        content=json.dumps(body).encode(),
        request=request,
    )


def _is_rpc_error(raw: bytes) -> bool:
    try:
        body = json.loads(raw)
    except ValueError:
        return False
    return isinstance(body, dict) and isinstance(body.get("error"), dict)


def _code_of(raw: bytes) -> str | None:
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, str) else None


def _unsigned(response: httpx2.Response) -> bool:
    return response.status_code == 401 or 300 <= response.status_code < 400


def _same(
    response: httpx2.Response, raw: bytes, request: httpx2.Request
) -> httpx2.Response:
    return httpx2.Response(
        response.status_code,
        headers={"content-type": "application/json"},
        content=raw,
        request=request,
    )


def _said(status: int, raw: bytes) -> str:
    text = f"the App answered {status}"
    if code := _code_of(raw):
        text += f" ({code})"
    if status == 404:
        text += "; restart the bridge if the App moved"
    if 200 <= status < 300:
        text += " with no JSON"
    return text


class _Signing(httpx2.AsyncBaseTransport):
    def __init__(
        self,
        inner: httpx2.AsyncBaseTransport,
        headers: Headers,
        refresh: Refresh,
        signin_needed: str,
    ) -> None:
        self._inner, self._headers, self._refresh = inner, headers, refresh
        self._needed = signin_needed

    async def _send(self, request: httpx2.Request) -> httpx2.Response:
        request.headers.update(await asyncio.to_thread(self._headers))
        return await self._inner.handle_async_request(request)

    async def _signed(self, request: httpx2.Request) -> httpx2.Response:
        """One answer from the proxy, after one fresh sign-in if it answered 401 or a
        redirect; a sign-in that is still refused ends in `signin_needed`."""
        try:
            response = await self._send(request)
            if _unsigned(response):
                await response.aclose()
                await asyncio.to_thread(self._refresh)
                response = await self._send(request)
        except OSError:
            return _error(request, 401, self._needed)
        if _unsigned(response):
            await response.aclose()
            return _error(request, 401, self._needed)
        return response

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        response = await self._signed(request)
        kind = response.headers.get("content-type", "").lower()
        if response.status_code == 202 or (
            200 <= response.status_code < 300
            and kind.startswith(("application/json", "text/event-stream"))
        ):
            return response
        raw = await response.aread()
        await response.aclose()
        if kind.startswith("application/json") and _is_rpc_error(raw):
            return _same(response, raw, request)
        status = response.status_code
        return _error(request, 502 if status < 300 else status, _said(status, raw))

    async def aclose(self) -> None:
        await self._inner.aclose()


VERSION_META = "io.modelcontextprotocol/protocolVersion"


class _Routing:
    """The HTTP mirror of what a message says (`MCP-Protocol-Version`, `Mcp-Method`,
    `Mcp-Name` and the `Mcp-Param-*` of a listed tool), which a client over stdio does not
    send and the 2026 HTTP wire asks for. It reads the messages as they pass and changes
    none of them."""

    def __init__(self) -> None:
        self._asked: dict[Any, str] = {}
        self._maps: dict[str, Any] = {}

    def stamp(self, message: SessionMessage) -> SessionMessage:
        body = message.message
        method = getattr(body, "method", None)
        if not isinstance(method, str):
            return message
        params = getattr(body, "params", None) or {}
        headers: dict[str, str] = {MCP_METHOD_HEADER: method}
        meta = params.get("_meta") or {}
        if isinstance(meta.get(VERSION_META), str):
            headers[MCP_PROTOCOL_VERSION_HEADER] = meta[VERSION_META]
        key = NAME_BEARING_METHODS.get(method)
        name = params.get(key) if key else None
        if isinstance(name, str):
            headers[MCP_NAME_HEADER] = encode_header_value(name)
            if method == "tools/call" and name in self._maps:
                headers |= mcp_param_headers(
                    self._maps[name], params.get("arguments") or {}
                )
        request_id = getattr(body, "id", None)
        if request_id is not None:
            self._asked[request_id] = method
        return SessionMessage(message.message, ClientMessageMetadata(headers=headers))

    def learn(self, message: SessionMessage) -> None:
        body = message.message
        asked = self._asked.pop(getattr(body, "id", None), None)
        result = getattr(body, "result", None)
        if asked == "tools/list" and isinstance(result, dict):
            for tool in result.get("tools") or []:
                if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                    self._maps[tool["name"]] = x_mcp_header_map(tool.get("inputSchema"))


async def relay_stdio(
    url: str,
    headers: Headers,
    refresh: Refresh,
    *,
    signin_needed: str = "sign-in needed",
) -> None:
    """Moves raw JSON-RPC messages between this process's stdio and the stateless
    streamable HTTP endpoint at `url`, until stdin ends.

    `headers()` gives the headers of the next request and `refresh()` fetches the sign-in
    again, once, when the server answers 401 or a redirect; a second failure, or a `headers()`
    that raises `OSError`, ends the request with `signin_needed`. No redirect is followed."""
    inner = httpx2.AsyncHTTPTransport(
        verify=ssl.create_default_context(), trust_env=False
    )
    timeout = httpx2.Timeout(
        CONNECT_SECONDS, read=CALL_SECONDS, write=WRITE_SECONDS, pool=CONNECT_SECONDS
    )
    async with (
        httpx2.AsyncClient(
            transport=_Signing(inner, headers, refresh, signin_needed),
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client,
        stdio_server() as (from_person, to_person),
        streamable_http_client(url, http_client=client, terminate_on_close=False) as (
            from_app,
            to_app,
        ),
    ):
        routing = _Routing()

        async def up() -> None:
            async for message in from_person:
                if not isinstance(message, Exception):
                    await to_app.send(routing.stamp(message))

        async def down() -> None:
            async for message in from_app:
                if isinstance(message, Exception):
                    print(f"bridge: {type(message).__name__}", file=sys.stderr)
                else:
                    routing.learn(message)
                    await to_person.send(message)

        answering = asyncio.create_task(down())
        try:
            await up()
        finally:
            answering.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await answering
            await to_person.aclose()


__all__ = ["relay_stdio"]
