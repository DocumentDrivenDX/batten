import asyncio
import json
import signal
import socket
from collections.abc import Awaitable, Callable
from types import FrameType

import uvicorn

Drain = Callable[[], Awaitable[object]]
GRACE_SECONDS = 5


class DrainingServer(uvicorn.Server):
    def __init__(
        self,
        config: uvicorn.Config,
        drain: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(config)
        self._drain = drain

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self._drain is not None:
            await self._drain()
        await super().shutdown(sockets)


class ReadyServer(DrainingServer):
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
        await asyncio.shield(super().shutdown(sockets))

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        if self.should_exit and sig == signal.SIGINT:
            self.force_exit = True
        self.should_exit = True
