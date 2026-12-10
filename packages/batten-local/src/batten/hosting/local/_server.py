"""Socket-bound readiness signal for the local command and native runner."""

import asyncio
import json
import socket
from collections.abc import Awaitable, Callable

import uvicorn


class ReadyServer(uvicorn.Server):
    """uvicorn waits for open connections before it stops the app, and an event stream never
    finishes by itself, so `drain` (end every stream) runs first on shutdown."""

    def __init__(
        self,
        config: uvicorn.Config,
        drain: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(config)
        self._drain = drain

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started:
            print(
                json.dumps({
                    "ready": True,
                    "url": f"http://127.0.0.1:{self.config.port}",
                }),
                flush=True,
            )

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self._drain is not None:
            await self._drain()
        await asyncio.shield(super().shutdown(sockets))
