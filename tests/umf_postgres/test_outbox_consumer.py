"""The consumer of the local outbox: receive what an action staged, handle, settle."""

from __future__ import annotations

import asyncio

import pytest
from batten.messaging import Delivery
from batten.umf_postgres.local.consumer import OutboxConsumer, Reject
from test_multirow import CHANNELS, EMIT, SUBMIT, Scripted, call, reply

pytestmark = pytest.mark.integration


async def staged_one(staged: Scripted) -> None:
    staged.raw = reply(SUBMIT[:1], [EMIT])
    assert (await staged.invoke(call())).status == "succeeded"


def consumer(database: str, seen: list[tuple[str, str]], **kw: str) -> OutboxConsumer:
    async def handle(resource: str, subscription: str, delivery: Delivery) -> None:
        seen.append((subscription, delivery.message.message_id))
        behave = kw.get(subscription)
        if behave == "reject":
            raise Reject
        if behave == "fail":
            raise RuntimeError("boom")

    return OutboxConsumer(database, CHANNELS, handle, retry_delay_ms=1)


async def test_each_subscription_receives_the_staged_message_once(
    database: str, staged: Scripted
) -> None:
    await staged_one(staged)
    seen: list[tuple[str, str]] = []
    found = consumer(database, seen)
    assert await found.drain() == 2
    assert sorted(s for s, _ in seen) == ["audit", "billing"]
    assert len({m for _, m in seen}) == 1
    assert await found.drain() == 0  # acked: nothing left
    await found.aclose()


async def test_a_failing_handler_is_retried_and_a_rejecting_one_is_not(
    database: str, staged: Scripted
) -> None:
    await staged_one(staged)
    seen: list[tuple[str, str]] = []
    found = consumer(database, seen, audit="fail", billing="reject")
    assert await found.drain() == 2
    await asyncio.sleep(0.05)
    assert await found.drain() == 1  # only the failed one is offered again
    assert [s for s, _ in seen] == ["audit", "billing", "audit"]
    await found.aclose()


async def test_run_stops_when_asked(database: str, staged: Scripted) -> None:
    await staged_one(staged)
    seen: list[tuple[str, str]] = []
    found = consumer(database, seen)
    stop = asyncio.Event()
    task = asyncio.create_task(found.run(stop, idle_s=0.01))
    await asyncio.sleep(0.5)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert len(seen) == 2
