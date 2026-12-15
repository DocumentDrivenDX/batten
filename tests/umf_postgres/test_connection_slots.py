"""The connection limit threads and event loops share."""

from __future__ import annotations

import asyncio
import threading

import pytest
from batten.umf_postgres.hosted import ConnectionSlots


async def test_async_callers_wait_their_turn_and_all_finish() -> None:
    slots, held, most, order = ConnectionSlots(3), 0, 0, []

    async def call(n: int) -> None:
        nonlocal held, most
        async with slots.ahold():
            held += 1
            most = max(most, held)
            order.append(n)
            await asyncio.sleep(0.001)
            held -= 1

    await asyncio.gather(*(call(n) for n in range(20)))
    assert most == 3 and order == list(range(20))


async def test_threads_and_the_event_loop_count_against_one_limit() -> None:
    slots, inside, release = ConnectionSlots(1), threading.Event(), threading.Event()

    def worker() -> None:
        with slots.hold():
            inside.set()
            assert release.wait(5)

    async def table() -> str:
        async with slots.ahold():
            return "ran"

    thread = asyncio.create_task(asyncio.to_thread(worker))
    assert await asyncio.to_thread(inside.wait, 5)
    waiting = asyncio.create_task(table())
    await asyncio.sleep(0.02)
    assert not waiting.done()
    release.set()
    assert await asyncio.wait_for(waiting, 5) == "ran"
    await thread


async def test_a_cancelled_waiter_gives_up_its_turn() -> None:
    slots = ConnectionSlots(1)

    async def wait() -> None:
        async with slots.ahold():
            pass

    async with slots.ahold():
        first, second = asyncio.create_task(wait()), asyncio.create_task(wait())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    await asyncio.wait_for(second, 5)


async def test_a_slot_handed_to_a_waiter_that_is_then_cancelled_is_not_lost() -> None:
    slots = ConnectionSlots(1)

    async def wait() -> None:
        async with slots.ahold():
            await asyncio.sleep(0)

    holder = slots.ahold()
    await holder.__aenter__()
    waiting = asyncio.create_task(wait())
    await asyncio.sleep(0)
    await holder.__aexit__(None, None, None)  # the slot now belongs to `waiting`
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await asyncio.wait_for(wait(), 5)


def test_a_limit_below_one_is_refused() -> None:
    with pytest.raises(ValueError, match="connection limits"):
        ConnectionSlots(0)
