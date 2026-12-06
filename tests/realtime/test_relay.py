"""Two brokers on one in-memory bus are two instances of one application."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from _relay_fake import MemoryRelayBus
from batten.capabilities import HostCapabilities, RealtimeBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.realtime import Broker, Limits, RealtimeError, channel
from test_realtime import SETTINGS, Capture, Clock, Gate, People, build


def instances(count=2, limits=Limits(), auto=True, bus=None):
    clock = Clock()
    bus = bus or MemoryRelayBus(clock, auto=auto)
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    built = []
    for _ in range(count):
        broker = Broker(People(), None, limits, clock, relay=bus.instance())
        capture = Capture()
        caps = HostCapabilities(
            Gate(), capture, SETTINGS, realtime=RealtimeBindingConfig(broker)
        )
        built.append((caps.context(scope), broker, capture))
    return built, bus, clock


async def settle():
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_a_message_reaches_a_viewer_on_another_instance_exactly_once():
    ((a, ba, _), (_, bb, _)), bus, _ = instances()
    own, remote = (
        await ba.subscribe("invoices", "sam"),
        await bb.subscribe("invoices", "kim"),
    )
    await settle()
    assert await channel(a, "invoices").publish({"n": 1}) == 1  # local count only
    assert (await remote.receive(0.1)).value == {"n": 1}
    assert (await own.receive(0.1)).value == {"n": 1}
    bus.poll()  # polling again repeats nothing
    assert await remote.receive(0.01) is None and await own.receive(0.01) is None


async def test_a_user_message_reaches_only_the_named_person_on_the_other_instance():
    ((a, _, _), (_, bb, _)), _, _ = instances()
    sam, kim = await bb.subscribe("inbox", "sam"), await bb.subscribe("inbox", "kim")
    await settle()
    await channel(a, "inbox").publish({"t": 1}, to="sam")
    assert await sam.receive(0.1) is not None and await kim.receive(0.01) is None


async def test_nothing_is_replayed_to_a_viewer_who_connects_later():
    ((a, _, _), (_, bb, _)), _, _ = instances()
    watcher = await bb.subscribe("invoices", "kim")
    await settle()
    await channel(a, "invoices").publish(1)
    late = await bb.subscribe("invoices", "sam")
    assert await watcher.receive(0.1) is not None and await late.receive(0.01) is None


async def test_the_relay_watches_only_while_an_instance_has_a_viewer():
    ((_, ba, _), _), bus, _ = instances()
    relay = ba._relay
    sub = await ba.subscribe("invoices", "sam")
    other = await ba.subscribe("invoices", "kim")
    await settle()
    sub.close()
    await settle()
    assert relay.watching == [True]
    other.close()
    await settle()
    assert relay.watching == [True, False]
    assert bus.handles[0].cursor is None


async def test_a_shared_ceiling_refuses_across_instances_and_delivers_nowhere():
    ((a, ba, _), (b, bb, _)), _, _ = instances(limits=Limits(publishes=2))
    mine, theirs = (
        await ba.subscribe("invoices", "sam"),
        await bb.subscribe("invoices", "kim"),
    )
    await settle()
    await channel(a, "invoices").publish(1)
    await channel(b, "invoices").publish(2)
    for sub in (mine, theirs):
        assert await sub.receive(0.1) is not None
        assert await sub.receive(0.1) is not None
    with pytest.raises(RealtimeError, match="backpressure"):
        await channel(a, "invoices").publish(3)
    assert await mine.receive(0.01) is None and await theirs.receive(0.01) is None


async def test_a_lost_relay_is_audited_and_local_viewers_still_get_the_message():
    ((a, ba, capture), _), bus, _ = instances()
    sub = await ba.subscribe("invoices", "sam")
    bus.failing = True
    assert await channel(a, "invoices").publish({"secret": "paid"}) == 1
    assert (await sub.receive(0.1)).value == {"secret": "paid"}
    assert capture.frames == [
        ("alex", "realtime:publish:invoices", "relay_lost", False)
    ]
    assert "paid" not in repr(capture.frames) and ba.relay_lost == 1
    bus.failing = False
    await channel(a, "invoices").publish(2)
    assert capture.frames[-1][2] == "ok"


async def test_a_broker_without_a_relay_audits_ok():
    ctx, broker, _, capture, _ = build()  # relay None: today's behaviour
    assert broker.has_relay is False
    await channel(ctx, "invoices").publish(1)
    assert capture.frames[-1][2] == "ok"


async def test_a_message_older_than_retention_is_purged_before_it_is_read():
    ((a, _, _), (_, bb, _)), bus, clock = instances(auto=False)
    sub = await bb.subscribe("invoices", "kim")
    await settle()
    await channel(a, "invoices").publish(1)
    clock.now += timedelta(seconds=31)
    await channel(a, "invoices").publish(2)  # purges the first row
    bus.poll()
    assert (await sub.receive(0.1)).value == 2 and await sub.receive(0.01) is None


async def test_subscription_caps_return_backpressure_per_person_and_per_process():
    ((_, broker, _), _), _, _ = instances(
        limits=Limits(subscribers_per_subject=2, subscriptions=3)
    )
    first = await broker.subscribe("invoices", "sam")
    await broker.subscribe("invoices", "sam")
    with pytest.raises(RealtimeError, match="backpressure"):
        await broker.subscribe("invoices", "sam")
    await broker.subscribe("invoices", "kim")
    with pytest.raises(RealtimeError, match="backpressure"):
        await broker.subscribe("invoices", "pat")
    first.close()
    await broker.subscribe("invoices", "sam")


async def test_aclose_ends_every_stream_and_closes_the_relay():
    ((_, broker, _), _), bus, _ = instances()
    subs = [await broker.subscribe("invoices", n) for n in ("sam", "kim")]
    waiting = [asyncio.create_task(s.receive(5)) for s in subs]
    await asyncio.sleep(0)
    await asyncio.wait_for(broker.aclose(), 1)
    assert [await asyncio.wait_for(w, 1) for w in waiting] == [None, None]
    assert broker.count() == 0 and bus.handles[0].closed
