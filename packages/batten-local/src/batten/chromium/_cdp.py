"""DevTools protocol over a pipe: NUL-delimited JSON, request ids, events, a read cap."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Callable
from typing import Any

Message = dict[str, Any]
Handler = Callable[[Message], None]


class CdpError(Exception):
    """The browser answered a command with an error, or the pipe closed or overflowed."""


class CdpPipe:
    """Speaks to a browser on two file descriptors. `limit` bounds any single message, so a
    page cannot make the host buffer without bound; exceeding it closes the pipe."""

    def __init__(
        self, read_fd: int, write_fd: int, limit: int, handler: Handler | None = None
    ) -> None:
        self._read_fd, self._write_fd, self._limit = read_fd, write_fd, limit
        self._handler = handler
        self._next = 0
        self._waiting: dict[int, asyncio.Future[Message]] = {}
        self._task: asyncio.Task[None] | None = None
        self.overflowed = False
        self.closed = asyncio.Event()

    def start(self) -> None:
        os.set_blocking(self._read_fd, False)
        loop = asyncio.get_running_loop()
        self._buffer = bytearray()
        loop.add_reader(self._read_fd, self._readable)

    def _readable(self) -> None:
        try:
            chunk = os.read(self._read_fd, 1 << 16)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:
            self.close()
            return
        self._buffer += chunk
        while (cut := self._buffer.find(b"\0")) >= 0:
            raw = bytes(self._buffer[:cut])
            del self._buffer[: cut + 1]
            self._dispatch(raw)
        if len(self._buffer) > self._limit:
            self.overflowed = True
            self.close()

    def _dispatch(self, raw: bytes) -> None:
        if len(raw) > self._limit:
            self.overflowed = True
            self.close()
            return
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        waiter = self._waiting.pop(message.get("id", -1), None)
        if waiter is not None and not waiter.done():
            waiter.set_result(message)
        elif "method" in message and self._handler is not None:
            self._handler(message)

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        with contextlib.suppress(Exception):
            asyncio.get_running_loop().remove_reader(self._read_fd)
        for waiter in self._waiting.values():
            if not waiter.done():
                waiter.set_exception(CdpError("closed"))
        self._waiting.clear()

    def send(
        self, method: str, params: Message | None = None, session: str | None = None
    ) -> asyncio.Future[Message]:
        """Write a command. Resolves with the whole reply (`result` or `error`)."""
        if self.closed.is_set():
            raise CdpError("closed")
        self._next += 1
        command: Message = {"id": self._next, "method": method, "params": params or {}}
        if session is not None:
            command["sessionId"] = session
        future: asyncio.Future[Message] = asyncio.get_running_loop().create_future()
        self._waiting[self._next] = future
        try:
            os.write(self._write_fd, json.dumps(command).encode() + b"\0")
        except OSError:
            self._waiting.pop(self._next, None)
            self.close()
            raise CdpError("closed") from None
        return future

    async def call(
        self, method: str, params: Message | None = None, session: str | None = None
    ) -> Message:
        reply = await self.send(method, params, session)
        if "error" in reply:
            raise CdpError(method)
        result = reply.get("result", {})
        return result if isinstance(result, dict) else {}
