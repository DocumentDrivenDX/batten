"""The HTTP servers: one that ends its event streams as it stops, and the local host's, which
also says when it is ready."""

import asyncio
import json
import signal
import socket
from collections.abc import Awaitable, Callable
from types import FrameType

import uvicorn

Drain = Callable[[], Awaitable[object]]
GRACE_SECONDS = 5  # how long the local host waits for a response that does not end


class DrainingServer(uvicorn.Server):
    """uvicorn waits for open connections before it stops the app, and an event stream never
    finishes by itself, so `drain` (end every stream) runs first on shutdown. A stream that
    `drain` does not end is cut after the config's `timeout_graceful_shutdown`."""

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
    """The local host's server: it prints a line when it is ready, and Ctrl-C ends `serve`
    normally."""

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
        """Stop, without the record from which uvicorn raises the signal again after `serve`.
        That would cancel the caller's own cleanup, and lose a running agent turn."""
        if self.should_exit and sig == signal.SIGINT:
            self.force_exit = True
        self.should_exit = True
