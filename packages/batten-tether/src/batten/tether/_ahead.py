"""A provider's stream, read while the text before is still being handed over."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import Any

from tether.client import (
    AttemptIdentity,
    AttemptRecorder,
    ModelPort,
    ModelRequest,
    StreamItem,
    TextDelta,
)

AHEAD = 64
JOINED = 1_000  # Tether drops a follower's text event over 16 KiB of JSON


class _InOrder:
    def __init__(
        self, recorder: AttemptRecorder, delivered: Callable[[], Awaitable[None]]
    ) -> None:
        self._recorder, self._delivered = recorder, delivered

    async def reserve(self) -> AttemptIdentity:
        await self._delivered()
        return await self._recorder.reserve()

    async def start(self, identity: AttemptIdentity, **facts: Any) -> None:
        await self._delivered()
        await self._recorder.start(identity, **facts)

    async def observe(
        self, identity: AttemptIdentity, receipt: Any, **facts: Any
    ) -> None:
        await self._delivered()
        await self._recorder.observe(identity, receipt, **facts)


def _joined(item: StreamItem, following: StreamItem | None) -> TextDelta | None:
    if not isinstance(item, TextDelta) or not isinstance(following, TextDelta):
        return None
    text = item.text + following.text
    if item.identity != following.identity or len(text) > JOINED:
        return None
    return item.model_copy(update={"text": text})


def _first(pieces: deque[StreamItem | None]) -> tuple[StreamItem | None, int]:
    item, taken = pieces.popleft(), 1
    while item is not None and pieces:
        both = _joined(item, pieces[0])
        if both is None:
            break
        pieces.popleft()
        item, taken = both, taken + 1
    return item, taken


async def _read(
    stream: AsyncIterator[StreamItem],
    room: asyncio.Semaphore,
    waiting: asyncio.Queue[StreamItem | None],
) -> None:
    try:
        async for item in stream:
            await room.acquire()
            waiting.put_nowait(item)
    finally:
        close = getattr(stream, "aclose", None)
        if close is not None:
            await close()


async def read_ahead(
    port: ModelPort, request: ModelRequest
) -> AsyncGenerator[StreamItem]:
    waiting: asyncio.Queue[StreamItem | None] = asyncio.Queue()
    room = asyncio.Semaphore(AHEAD)
    if request.attempts is not None:
        recorder = _InOrder(request.attempts, waiting.join)
        request = request.model_copy(update={"attempts": recorder})

    reader = asyncio.create_task(_read(port.stream(request), room, waiting))
    reader.add_done_callback(lambda _: waiting.put_nowait(None))
    pieces: deque[StreamItem | None] = deque()
    try:
        while True:
            if not pieces:
                pieces.append(await waiting.get())
            while not waiting.empty():
                pieces.append(waiting.get_nowait())
            item, taken = _first(pieces)
            if item is None:
                break
            for _ in range(taken):
                room.release()
            yield item
            for _ in range(taken):
                waiting.task_done()
        await reader
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
