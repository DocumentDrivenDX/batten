"""The PostgreSQL realtime relay across instances. The shared cases are in
`tests/realtime/test_relay.py`; these use several connection sources on one database."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.realtime import PostgresRealtimeRelay
from batten.realtime import ChannelSpec, Limits, Message, RealtimeError, RelayLost
from pgrelay import PgRelayBus
from pgsupport import SCHEMA
from psycopg import AsyncCursor, sql

pytestmark = pytest.mark.integration
SPEC = ChannelSpec("invoices", "invoice-event")
NOW = datetime(2026, 1, 1, tzinfo=UTC)


class Sink:
    def __init__(self) -> None:
        self.got: list[tuple[Message, str | None]] = []

    def __call__(self, message: Message, to: str | None) -> None:
        self.got.append((message, to))


@pytest.fixture
async def make(store_database):
    sources: list[ConnectionSource] = []
    relays: list[PostgresRealtimeRelay] = []

    def build(clock=lambda: NOW, **options):
        source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
        sources.append(source)
        relay = PostgresRealtimeRelay(
            source, "test.app", poll_interval_s=0.01, clock=clock, **options
        )
        relays.append(relay)
        return relay, source

    yield build
    for relay in relays:
        await relay.aclose()
    for source in sources:
        await source.aclose()


async def count(source: ConnectionSource, table: str) -> int:
    async def work(cur: AsyncCursor) -> int:
        await cur.execute(
            sql.SQL("SELECT count(*) FROM {}.{}").format(
                sql.Identifier(SCHEMA), sql.Identifier(table)
            )
        )
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])

    return await source.run(work)


async def eventually(check, seconds=3.0):
    for _ in range(int(seconds / 0.01)):
        if check():
            return
        await asyncio.sleep(0.01)
    assert check()


async def test_every_instance_receives_every_other_instances_messages_once_in_order(
    make,
):
    limit = Limits(publishes=10_000)
    senders = [make()[0] for _ in range(3)]
    sinks = [Sink() for _ in senders]
    for relay, sink in zip(senders, sinks, strict=True):
        relay.attach(sink)
        await relay.watch(True)
    await eventually(lambda: all(r.cursor is not None for r in senders))

    async def publish(index: int) -> None:
        for n in range(40):
            await senders[index].send(SPEC, [index, n], None, limit=limit)

    await asyncio.gather(*(publish(i) for i in range(3)))
    await eventually(lambda: all(len(s.got) == 80 for s in sinks))
    await asyncio.sleep(0.1)  # nothing arrives twice
    for index, sink in enumerate(sinks):
        values = [cast("list[int]", m.value) for m, _ in sink.got]
        assert len(values) == 80 and len({tuple(v) for v in values}) == 80
        assert all(v[0] != index for v in values)  # a sender never hears itself
        for other in range(3):  # per-sender order holds
            seen = [v[1] for v in values if v[0] == other]
            assert seen == sorted(seen)
    assert {r.cursor for r in senders} == {120}  # the head row gave contiguous numbers


async def test_the_shared_ceiling_holds_across_instances(make):
    relays = [make()[0] for _ in range(3)]
    limit = Limits(publishes=5, window_seconds=3600)

    async def one(n: int):
        try:
            await relays[n % 3].send(SPEC, n, None, limit=limit)
        except RealtimeError as error:
            return error.code

    results = await asyncio.gather(*(one(n) for n in range(12)))
    assert results.count(None) == 5 and results.count("backpressure") == 7


async def test_a_new_instance_sees_only_later_messages(make):
    sender, _ = make()
    await sender.send(SPEC, "before", None, limit=Limits())
    late, _ = make()
    sink = Sink()
    late.attach(sink)
    await late.watch(True)
    await eventually(lambda: late.cursor is not None)
    await sender.send(SPEC, "after", None, limit=Limits())
    await eventually(lambda: len(sink.got) == 1)
    assert sink.got[0][0].value == "after"


async def test_a_user_message_keeps_its_addressee(make):
    sender, _ = make()
    reader, _ = make()
    sink = Sink()
    reader.attach(sink)
    await reader.watch(True)
    await eventually(lambda: reader.cursor is not None)
    await sender.send(SPEC, 1, "user:sam@example.test", limit=Limits())
    await eventually(lambda: len(sink.got) == 1)
    assert sink.got[0][1] == "user:sam@example.test"


async def test_non_ascii_and_nul_payloads_round_trip(make):
    sender, _ = make()
    reader, _ = make()
    sink = Sink()
    reader.attach(sink)
    await reader.watch(True)
    await eventually(lambda: reader.cursor is not None)
    value = {"text": "été-ü\u0000z", "n": [1, 2.5, None]}
    await sender.send(SPEC, value, None, limit=Limits())
    await eventually(lambda: len(sink.got) == 1)
    assert sink.got[0][0].value == value


async def test_messages_past_retention_are_purged_and_unread_ones_are_kept(make):
    clock = {"now": NOW}
    sender, source = make(clock=lambda: clock["now"], retention_s=30)
    await sender.send(SPEC, 1, None, limit=Limits())
    clock["now"] += timedelta(seconds=10)
    await sender.send(SPEC, 2, None, limit=Limits())
    assert await count(source, "realtime_events") == 2
    clock["now"] += timedelta(seconds=25)  # the first is 35 s old, the second 25 s
    await sender.send(SPEC, 3, None, limit=Limits())
    assert await count(source, "realtime_events") == 2


async def test_a_message_over_the_relay_size_is_refused_as_lost(make):
    sender, source = make()
    with pytest.raises(RelayLost):
        await sender.send(SPEC, "x" * 70_000, None, limit=Limits())
    assert await count(source, "realtime_events") == 0


async def test_a_failed_send_writes_nothing_and_the_next_one_works(store_database):
    bus = PgRelayBus(store_database, lambda: NOW, True)
    relay = bus.instance()
    try:
        bus.failing = True
        with pytest.raises(RelayLost):
            await relay.send(SPEC, 1, None, limit=Limits())
        bus.failing = False
        await relay.send(SPEC, 2, None, limit=Limits())
        assert await count(relay._source, "realtime_events") == 1
    finally:
        await bus.aclose()


async def test_a_poller_resumes_from_its_cursor_after_the_store_returns(store_database):
    bus = PgRelayBus(store_database, lambda: NOW, True)
    sender, reader = bus.instance(), bus.instance()
    sink = Sink()
    reader.attach(sink)
    try:
        await reader.watch(True)
        await sender.send(SPEC, 1, None, limit=Limits())
        await eventually(lambda: len(sink.got) == 1)
        bus.failing = True
        await asyncio.sleep(0.05)
        bus.failing = False
        await bus.instance().send(SPEC, 2, None, limit=Limits())
        await eventually(lambda: len(sink.got) == 2, seconds=5)
        await asyncio.sleep(0.1)
        assert [m.value for m, _ in sink.got] == [1, 2]
    finally:
        await bus.aclose()


async def test_polling_stops_when_nobody_watches(make):
    relay, _ = make()
    await relay.watch(True)
    await eventually(lambda: relay.cursor is not None)
    await relay.watch(False)
    assert relay.cursor is None
    await relay.watch(False)  # idempotent
