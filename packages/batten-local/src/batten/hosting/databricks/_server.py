from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress

import uvicorn
from batten.hosting.local.artifacts import (
    CompanionListener,
    DrainingServer,
    serve_alongside,
)
from starlette.types import ASGIApp, Receive, Scope, Send

from ._unreached import STATUS, UNREACHED, unreached

DRAIN_SECONDS = 10


class _Watched:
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
    companions: Sequence[CompanionListener] = (),
) -> None:
    watched = _Watched(app)
    config = uvicorn.Config(
        watched,
        host="0.0.0.0",
        port=port,
        proxy_headers=False,
        access_log=False,
        timeout_graceful_shutdown=DRAIN_SECONDS,
    )
    server = DrainingServer(config, drain)
    try:
        with suppress(KeyboardInterrupt):
            if companions:
                asyncio.run(serve_alongside(server, companions))
            else:
                server.run()
    except SystemExit:
        if server.started or watched.failure is None:
            raise
        print(f"deployment {unreached(watched.failure)}", file=sys.stderr)
        raise SystemExit(STATUS) from None


__all__ = ["DrainingServer", "serve"]
