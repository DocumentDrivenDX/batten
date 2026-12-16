"""The HTTP server of a deployed host."""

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

DRAIN_SECONDS = 10  # an App has 15 s between SIGTERM and SIGKILL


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
    companions: Sequence[CompanionListener] = (),
) -> None:
    """Serve until SIGTERM, then run `drain`, which ends the host's event streams, and wait at
    most `DRAIN_SECONDS` for the responses still open. A host that could not reach its database
    as it started leaves with status 2 and a code; any other failed start leaves with uvicorn's
    own status, 3. Each bound companion (SD-023) is served on its own socket once the host has
    started, and stops with it."""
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
    except SystemExit:  # uvicorn logged why the application did not start
        if server.started or watched.failure is None:
            raise
        print(f"deployment {unreached(watched.failure)}", file=sys.stderr)
        raise SystemExit(STATUS) from None


__all__ = ["DrainingServer", "serve"]
