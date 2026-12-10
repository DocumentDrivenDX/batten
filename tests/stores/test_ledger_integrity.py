"""PostgresEventStore: MACs, head checks and what the runtime role may not do."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime

import psycopg
import pytest
from batten.permissions import Event, PermissionsError, canonical, digest
from batten.postgres import ConnectionSource, SourceSettings, StoreUnavailable
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from pgsupport import SCHEMA, PgServer, q

pytestmark = pytest.mark.integration
AT = datetime(2026, 1, 1, tzinfo=UTC).isoformat()


def events(count: int, head: str = "", start: int = 0) -> list[Event]:
    found = []
    for n in range(start + 1, start + count + 1):
        body = {"n": n}
        head = digest([head, n, AT, "requested", f"s{n}", "actor", body])
        found.append(Event(n, AT, "requested", f"s{n}", "actor", body, "", head))
    return found


@pytest.fixture
async def stores(
    store_database: str, ledger_keys: LedgerKeys
) -> AsyncIterator[Callable[[LedgerKeys | None], PostgresEventStore]]:
    sources: list[ConnectionSource] = []

    def make(keys: LedgerKeys | None = None) -> PostgresEventStore:
        source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=2))
        sources.append(source)
        return PostgresEventStore(source, keys=keys or ledger_keys)

    yield make
    for source in sources:
        await source.aclose()


def superuser(pg_server: PgServer, store_database: str, statement: str) -> list:
    name = store_database.split("dbname=")[-1].split()[0]
    with psycopg.connect(pg_server.conninfo("postgres", name), autocommit=True) as conn:
        conn.execute(q(f'ALTER TABLE "{SCHEMA}".permission_events DISABLE TRIGGER ALL'))
        try:
            cur = conn.execute(q(statement))
            return cur.fetchall() if cur.description else []
        finally:
            conn.execute(
                q(f'ALTER TABLE "{SCHEMA}".permission_events ENABLE TRIGGER ALL')
            )


async def test_a_forged_event_and_head_without_the_key_are_refused(
    pg_server, store_database, stores
):
    store = stores(None)
    chain = events(2)
    await store.append(0, chain)
    forged = events(1, chain[-1].hash, start=2)[0]
    superuser(
        pg_server,
        store_database,
        f"INSERT INTO \"{SCHEMA}\".permission_events VALUES ('default', 3, '{AT}',"
        f" 'granted', 's3', 'mallory', '{canonical(forged.body)}', '', '{forged.hash}',"
        " 'deadbeefdeadbeef', 'bad');"
        f" UPDATE \"{SCHEMA}\".permission_heads SET seq = 3, hash = '{forged.hash}'",
    )
    with pytest.raises(PermissionsError) as caught:
        await stores(None).read(0, 10)
    assert (caught.value.code, caught.value.detail) == (
        "ledger_unavailable",
        "integrity",
    )


async def test_an_altered_row_is_refused(pg_server, store_database, stores):
    store = stores(None)
    await store.append(0, events(2))
    superuser(
        pg_server,
        store_database,
        f"UPDATE \"{SCHEMA}\".permission_events SET actor = 'someone-else' WHERE seq = 2",
    )
    with pytest.raises(PermissionsError) as caught:
        await store.read(0, 10)
    assert caught.value.detail == "integrity"


async def test_a_deleted_middle_event_is_a_gap(pg_server, store_database, stores):
    store = stores(None)
    await store.append(0, events(3))
    superuser(
        pg_server,
        store_database,
        f'DELETE FROM "{SCHEMA}".permission_events WHERE seq = 2',
    )
    with pytest.raises(PermissionsError) as caught:
        await store.read(0, 10)
    assert caught.value.detail == "integrity"


async def test_events_without_a_head_are_refused(pg_server, store_database, stores):
    store = stores(None)
    await store.append(0, events(1))
    superuser(pg_server, store_database, f'DELETE FROM "{SCHEMA}".permission_heads')
    with pytest.raises(PermissionsError) as caught:
        await store.read(0, 10)
    assert caught.value.detail == "integrity"


async def test_a_head_moved_back_is_refused_by_the_instance_that_saw_the_newer_one(
    pg_server, store_database, stores
):
    seen, fresh = stores(None), stores(None)
    first = events(2)
    await seen.append(0, first)
    (old_head,) = superuser(
        pg_server,
        store_database,
        f'SELECT seq, hash, key_id, mac FROM "{SCHEMA}".permission_heads',
    )
    await seen.append(2, events(1, first[-1].hash, start=2))
    assert len(await seen.read(0, 10)) == 3
    superuser(
        pg_server,
        store_database,
        f'DELETE FROM "{SCHEMA}".permission_events WHERE seq = 3;'
        f' UPDATE "{SCHEMA}".permission_heads SET seq = {old_head[0]},'
        f" hash = '{old_head[1]}', key_id = '{old_head[2]}', mac = '{old_head[3]}'",
    )
    with pytest.raises(PermissionsError) as caught:
        await seen.read(0, 10)
    assert caught.value.detail == "integrity"
    # The residual the design records: an instance that never saw the newer head cannot tell.
    assert len(await fresh.read(0, 10)) == 2


async def test_another_key_cannot_read_or_extend_the_log(stores, ledger_keys):
    await stores(None).append(0, events(1))
    stranger = stores(LedgerKeys(secrets.token_bytes(32)))
    for call in (
        stranger.read(0, 10),
        stranger.append(1, events(1, events(1)[0].hash, 1)),
    ):
        with pytest.raises(PermissionsError) as caught:
            await call
        assert caught.value.detail == "integrity"
    retired = stores(LedgerKeys(secrets.token_bytes(32), (ledger_keys.current,)))
    assert len(await retired.read(0, 10)) == 1


async def test_append_rechecks_the_chain_from_the_head(stores):
    store = stores(None)
    first = events(1)
    await store.append(0, first)
    wrong = events(1, "not-the-head", start=1)
    with pytest.raises(PermissionsError) as caught:
        await store.append(1, wrong)
    assert (caught.value.code, caught.value.detail) == ("invalid_request", "chain")
    assert len(await store.read(0, 10)) == 1


async def test_the_runtime_role_cannot_change_or_truncate_events(stores, store_source):
    await stores(None).append(0, events(1))
    for statement in (
        f"UPDATE \"{SCHEMA}\".permission_events SET actor = 'x'",
        f'DELETE FROM "{SCHEMA}".permission_events',
        f'TRUNCATE "{SCHEMA}".permission_events',
    ):

        async def change(cur, statement=statement):
            await cur.execute(q(statement))

        with pytest.raises(StoreUnavailable):
            await store_source.run(change, retry=False)


async def test_keys_are_never_in_a_repr_or_an_error(stores, ledger_keys):
    assert ledger_keys.current.hex() not in repr(ledger_keys)
    assert repr(ledger_keys.current) not in repr(ledger_keys)
    with pytest.raises(ValueError, match="32 bytes"):
        LedgerKeys(b"short")


async def test_reads_can_complete_out_of_snapshot_order(stores, monkeypatch):
    store = stores(None)
    first = events(1)
    await store.append(0, first)
    started, resume = asyncio.Event(), asyncio.Event()
    run = store._source.run

    async def delay_first(work):
        result = await run(work)
        if not started.is_set():
            started.set()
            await resume.wait()
        return result

    monkeypatch.setattr(store._source, "run", delay_first)
    earlier = asyncio.create_task(store.read(0, 10))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        second = events(1, first[-1].hash, start=1)
        await store.append(1, second)
        assert list(await store.read(0, 10)) == first + second
    finally:
        resume.set()
        await earlier
    assert list(earlier.result()) == first


async def test_initial_append_after_empty_snapshot_is_not_an_orphan(
    stores, monkeypatch
):
    reader, writer = stores(None), stores(None)
    observed, resume = asyncio.Event(), asyncio.Event()
    head = reader._head

    async def pause(cursor):
        result = await head(cursor)
        observed.set()
        await resume.wait()
        return result

    monkeypatch.setattr(reader, "_head", pause)
    initial = asyncio.create_task(reader.read(0, 10))
    try:
        await asyncio.wait_for(observed.wait(), timeout=5)
        batch = events(1)
        await writer.append(0, batch)
    finally:
        resume.set()
        await initial
    assert not initial.result()
    assert list(await reader.read(0, 10)) == batch
