"""The harness's stream reader keeps reading after a wait that timed out."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from two_hosts import Stream


async def late(delay: float) -> AsyncIterator[str]:
    yield ": open\n\n"
    await asyncio.sleep(delay)
    yield 'event: message\ndata: {"value": {"text": "probe-1"}}\n\n'


async def test_a_wait_that_times_out_can_be_repeated() -> None:
    stream = Stream(200, late(0.3))
    try:
        await stream.until(": open")
        with pytest.raises(TimeoutError):
            await stream.until("probe-", seconds=0.05)
        await stream.until("probe-", seconds=2)
        assert stream.messages() == [{"value": {"text": "probe-1"}}]
    finally:
        await stream.close()


async def test_a_stream_that_ends_says_so() -> None:
    stream = Stream(200, late(0))
    try:
        await stream.until("probe-")
        with pytest.raises(EOFError):
            await stream.until("never")
    finally:
        await stream.close()
