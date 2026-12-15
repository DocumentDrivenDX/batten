"""The HTTP server of a deployed host."""

from __future__ import annotations

import socket
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

import uvicorn
from starlette.types import ASGIApp, Receive, Scope, Send

from ._unreached import STATUS, UNREACHED, unreached


class DrainingServer(uvicorn.Server):
    """uvicorn waits for open connections before it stops the app, and an event stream never
    finishes by itself, so `drain` (end every stream) runs first on shutdown. Apps must exit
    within 15 s of SIGTERM."""

    def __init__(
        self, config: uvicorn.Config, drain: Callable[[], Awaitable[None]]
    ) -> None:
        super().__init__(config)
        self._drain = drain

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        await self._drain()
        await super().shutdown(sockets)


class _Watched:
    """The application, remembering a database it could not reach while it started."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.failure: Exception | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.app(scope, receive, send)
        except UNREACHED as error:
            if scope["type"] == "lifespan":
                self.failure = error
            raise


def serve(
    app: ASGIApp,
    port: int,
    drain: Callable[[], Awaitable[None]] | None = None,
    **options: Any,
) -> None:
    """Serve until SIGTERM. A host that could not reach its database as it started leaves with
    status 2 and a code; any other failed start leaves with uvicorn's own status, 3."""
    watched = _Watched(app)
    config = uvicorn.Config(
        watched,
        host="0.0.0.0",
        port=port,
        proxy_headers=False,
        access_log=False,
        **options,
    )
    server = uvicorn.Server(config) if drain is None else DrainingServer(config, drain)
    try:
        with suppress(KeyboardInterrupt):
            server.run()
    except SystemExit:  # uvicorn logged why the application did not start
        if server.started or watched.failure is None:
            raise
        print(f"deployment {unreached(watched.failure)}", file=sys.stderr)
        raise SystemExit(STATUS) from None


__all__ = ["DrainingServer", "serve"]
