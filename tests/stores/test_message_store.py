"""PostgresMessageStore: what only a shared database can show."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from batten.messaging import (
    EncodedPayload,
    Limits,
    MessagingError,
    OutgoingMessage,
    Requirement,
)
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.messaging import PostgresMessageStore
from pgsupport import COMPONENTS, SCHEMA, PgServer, q
from psycopg import sql

pytestmark = pytest.mark.integration
SCOPE = "test-app"
QUEUE = Requirement(
    "jobs",
    "queue",
    ("work",),
    ("p",),
    frozenset({"publish", "receive", "ack"}),
    frozenset({"idempotent_publish"}),
)
TOPIC = Requirement(
    "events",
    "topic",
    ("a", "b"),
    ("p",),
    frozenset({"publish", "receive", "ack"}),
    frozenset({"fanout"}),
)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def msg(mid: str, body: bytes = b"{}") -> OutgoingMessage:
    return OutgoingMessage(mid, EncodedPayload("p", body))


@pytest.fixture
async def make(
    store_database: str,
) -> AsyncIterator[Callable[..., PostgresMessageStore]]:
    sources: list[ConnectionSource] = []

    def build(clock: Clock | None = None, **kwargs: int) -> PostgresMessageStore:
        source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=3))
        sources.append(source)
        return PostgresMessageStore(source, SCOPE, clock=clock, **kwargs)

    first = build()
    await first._source.prepare(COMPONENTS)
    await first.provision([QUEUE, TOPIC])
    yield build
    for source in sources:
        await source.aclose()


def rows(pg_server: PgServer, store_database: str, statement: str) -> list:
    name = store_database.split("dbname=")[-1].split()[0]
    with psycopg.connect(pg_server.conninfo("postgres", name), autocommit=True) as conn:
        # As the runtime role: an App's login is a member of it and owns no schema.
        conn.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(f"{SCHEMA}_runtime")))
        return conn.execute(q(statement)).fetchall()


async def test_four_consumers_on_two_pools_ack_each_message_exactly_once(make):
    publisher, limits = make(), Limits()
    consumers = [make(), make(), make(), make()]
    for n in range(80):
        await publisher.publish(QUEUE, msg(f"m{n}"), "p", limits)
    seen: Counter[str] = Counter()

    async def consume(store: PostgresMessageStore) -> None:
        while True:
            got = await store.receive(QUEUE, "work", 5, 0, 5000, limits)
            if not got:
                return
            for d in got:
                seen[d.message.message_id] += 1
                await store.settle(QUEUE, "work", d.receipt, "ack", "", 0, limits)

    await asyncio.gather(*(consume(c) for c in consumers))
    assert len(seen) == 80 and set(seen.values()) == {1}


async def test_concurrent_publishers_cannot_pass_the_pending_limit(make):
    limits = Limits(max_pending_bytes=10 * 4)
    stores = [make() for _ in range(3)]
    results = await asyncio.gather(
        *(
            stores[n % 3].publish(QUEUE, msg(f"m{n}", b"1234"), "p", limits)
            for n in range(24)
        ),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, MessagingError)]
    assert len(refused) == 14
    assert {r.code for r in refused} == {"limit_exceeded"}
    got = await stores[0].receive(QUEUE, "work", 50, 0, 1000, limits)
    assert len(got) == 10  # and no delivery exists for a refused message


async def test_one_message_id_from_ten_publishers_is_one_message(
    make, pg_server, store_database
):
    limits = Limits()
    stores = [make() for _ in range(3)]
    receipts = await asyncio.gather(
        *(stores[n % 3].publish(TOPIC, msg("same"), "p", limits) for n in range(10))
    )
    assert len({r.accepted_at for r in receipts}) == 1
    assert sum(not r.deduplicated for r in receipts) == 1
    (count,) = rows(
        pg_server,
        store_database,
        f'SELECT count(*) FROM "{SCHEMA}".messaging_deliveries',
    )[0:1]
    assert count[0] == 2  # one per subscription


async def test_a_lease_that_lapses_is_reclaimed_by_another_instance(make):
    clock, limits = Clock(), Limits()
    a, b = make(clock), make(clock)
    await a.publish(QUEUE, msg("m"), "p", limits)
    (held,) = await a.receive(QUEUE, "work", 1, 0, 1000, limits)
    clock.now += timedelta(seconds=2)
    (again,) = await b.receive(QUEUE, "work", 1, 0, 1000, limits)
    assert again.attempt == 2
    with pytest.raises(MessagingError, match="lease_lost"):
        await a.settle(QUEUE, "work", held.receipt, "ack", "", 0, limits)
    await b.settle(QUEUE, "work", again.receipt, "ack", "", 0, limits)


async def test_ack_and_extend_of_one_delivery_have_one_outcome(make):
    limits = Limits()
    a, b = make(), make()
    await a.publish(QUEUE, msg("m"), "p", limits)
    (held,) = await a.receive(QUEUE, "work", 1, 0, 5000, limits)
    results = await asyncio.gather(
        a.settle(QUEUE, "work", held.receipt, "ack", "", 0, limits),
        b.extend(QUEUE, "work", held.receipt, 5000, limits),
        return_exceptions=True,
    )
    assert any(not isinstance(r, Exception) for r in results)
    assert not await a.receive(QUEUE, "work", 1, 0, 5000, limits)


async def test_a_topology_that_was_not_provisioned_is_refused(make):
    store, limits = make(), Limits()
    other = Requirement(
        "jobs", "topic", ("x", "y"), ("p",), frozenset(), QUEUE.features
    )
    with pytest.raises(ValueError, match="topology differs: jobs"):
        await store.prepare([other])
    with pytest.raises(ValueError, match="topology differs: jobs"):
        await store.provision([other])
    with pytest.raises(MessagingError, match="binding_changed"):
        await store.publish(other, msg("m"), "p", limits)
    unknown = Requirement("nope", "queue", ("work",), ("p",), frozenset(), frozenset())
    with pytest.raises(MessagingError, match="binding_changed"):
        await store.publish(unknown, msg("m"), "p", limits)
    await store.prepare([QUEUE, TOPIC])
    await store.provision([QUEUE, TOPIC])  # repeating adds nothing and refuses nothing


async def test_expired_and_exhausted_work_frees_pending_space_and_is_purged(make):
    clock = Clock()
    limits = Limits(
        max_attempts=1,
        max_pending_bytes=8,
        message_retention_ms=60_000,
        dedup_ms=1000,
        max_claim_lifetime_ms=60_000,
        max_visibility_ms=1000,
        recovery_ms=1000,
        terminal_retention_ms=120_000,
    )
    store = make(clock)
    await store.publish(QUEUE, msg("a", b"1234"), "p", limits)
    await store.publish(QUEUE, msg("b", b"1234"), "p", limits)
    with pytest.raises(MessagingError, match="limit_exceeded"):
        await store.publish(QUEUE, msg("c", b"1234"), "p", limits)
    (held,) = await store.receive(QUEUE, "work", 1, 0, 1000, limits)
    clock.now += timedelta(seconds=2)  # a's lease lapsed on its only attempt
    await store.publish(QUEUE, msg("c", b"1234"), "p", limits)  # exhausted a made room
    assert (await store.maintain(limits)).exhausted == 1
    clock.now += timedelta(seconds=120)  # past retention for b and c
    report = await store.maintain(limits)
    assert (report.expired, report.purged) == (2, 0)  # settled rows are kept a while
    clock.now += timedelta(seconds=130)
    assert (await store.maintain(limits)).purged == 3
    assert await store.lookup(QUEUE, held.message.message_id) is None


async def test_a_store_that_cannot_reach_the_database_is_unavailable(make):
    dead = ConnectionSource(
        SourceSettings(
            "host=/nonexistent dbname=x user=x", SCHEMA, acquire_timeout_s=0.3
        )
    )
    store = PostgresMessageStore(dead, SCOPE)
    with pytest.raises(MessagingError) as caught:
        await store.lookup(QUEUE, "m")
    assert (caught.value.code, caught.value.effect) == ("unavailable", "none")
    assert "nonexistent" not in str(caught.value)
    await dead.aclose()


async def test_the_runtime_role_cannot_rewrite_history(make, store_database):
    store = make()
    await store.publish(QUEUE, msg("m"), "p", Limits())
    with psycopg.connect(store_database, autocommit=True) as conn:
        conn.execute(q(f'SET ROLE "{SCHEMA}_runtime"'))
        for statement in (
            f'DELETE FROM "{SCHEMA}".messaging_resources',
            f"UPDATE \"{SCHEMA}\".messaging_messages SET body = ''::bytea",
            f'TRUNCATE "{SCHEMA}".messaging_deliveries',
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(q(statement))
