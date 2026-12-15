"""The HTTP server of a deployed host."""

from __future__ import annotations

import socket
from collections.abc import Awaitable, Callable

import uvicorn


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
