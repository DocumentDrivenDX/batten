"""A provider's stream, read while the text before is still being handed over.

Tether asks a gate for each piece of text it is given and takes the next only afterwards, so a
model that is faster than a gate falls behind. Here the text that arrived in the meantime is
handed over as one piece, under one gate. Nothing waits for more text to come."""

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

AHEAD = 64  # items read and not yet taken
JOINED = 1_000
"""Characters of a joined piece. Tether drops a follower's text event over 16 KiB of JSON, and a
character takes at most 12 bytes of it."""


class _InOrder:
    """The session's recorder, as a provider that is read ahead sees it. The journal takes what
    the provider reports only after the text before it was handed over, as without reading ahead."""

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
    """Both as one piece, when they are text of one attempt and not too long together."""
    if not isinstance(item, TextDelta) or not isinstance(following, TextDelta):
        return None
    text = item.text + following.text
    if item.identity != following.identity or len(text) > JOINED:
        return None
    return item.model_copy(update={"text": text})


def _first(pieces: deque[StreamItem | None]) -> tuple[StreamItem | None, int]:
    """Take the first item with the text that joins it, and say how many items that was."""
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
    """The items of `port.stream(request)` in order, then its error if it has one. An item is
    handed over when the next is asked for. Closing this closes the provider's stream."""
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
