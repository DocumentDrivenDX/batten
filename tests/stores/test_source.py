"""ConnectionSource.run, prepare and database_now against a real PostgreSQL 18."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import psycopg
import pytest
from batten.postgres import (
    ConnectionSource,
    SourceSettings,
    StoreUnavailable,
    database_now,
)
from pgsupport import COMPONENTS, SCHEMA, PgServer, q

pytestmark = pytest.mark.integration


async def test_run_commits_and_runs_as_the_runtime_role(store_source: ConnectionSource):
    async def work(cur):
        await cur.execute("SELECT current_user, current_setting('search_path')")
        return await cur.fetchone()

    assert await store_source.run(work) == (f"{SCHEMA}_runtime", "pg_catalog")


async def test_no_prepared_statements_are_kept(store_source: ConnectionSource):
    async def work(cur):
        for _ in range(8):
            await cur.execute("SELECT 1")
        await cur.execute("SELECT count(*) FROM pg_prepared_statements")
        return (await cur.fetchone())[0]

    assert await store_source.run(work) == 0


async def test_work_that_raises_rolls_back_and_propagates(
    store_source: ConnectionSource,
):
    async def work(cur):
        await cur.execute(
            f"INSERT INTO \"{SCHEMA}\".permission_heads VALUES ('x', 0, '', 'k', 'm')"
        )
        raise KeyError("on purpose")

    with pytest.raises(KeyError):
        await store_source.run(work)

    async def count(cur):
        await cur.execute(f'SELECT count(*) FROM "{SCHEMA}".permission_heads')
        return (await cur.fetchone())[0]

    assert await store_source.run(count) == 0


async def test_database_errors_are_store_unavailable_without_native_text(
    store_source: ConnectionSource,
):
    async def work(cur):
        await cur.execute("SELECT * FROM no_such_table_anywhere")

    with pytest.raises(StoreUnavailable) as caught:
        await store_source.run(work)
    assert not caught.value.ambiguous and "no_such_table" not in str(caught.value)


async def test_a_retryable_failure_before_commit_is_retried(
    store_source: ConnectionSource,
):
    attempts = []

    async def work(cur):
        attempts.append(1)
        if len(attempts) < 3:
            raise psycopg.errors.SerializationFailure("first attempts fail")
        return len(attempts)

    assert await store_source.run(work) == 3
    attempts.clear()
    with pytest.raises(StoreUnavailable):
        await store_source.run(work, retry=False)
    assert len(attempts) == 1


async def test_terminating_the_backend_gives_unavailable_then_recovers(
    store_source: ConnectionSource,
):
    async def kill(cur):
        await cur.execute("SELECT pg_terminate_backend(pg_backend_pid())")
        await cur.execute("SELECT 1")

    with pytest.raises(StoreUnavailable):
        await store_source.run(kill, retry=False)

    async def ok(cur):
        await cur.execute("SELECT 1")
        return (await cur.fetchone())[0]

    assert await store_source.run(ok) == 1


async def test_cancelling_the_caller_during_commit_leaves_all_or_nothing(
    store_source: ConnectionSource,
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def work(cur):
        await cur.execute(
            f"INSERT INTO \"{SCHEMA}\".permission_heads VALUES ('c', 0, '', 'k', 'm')"
        )
        entered.set()
        await release.wait()

    caller = asyncio.create_task(store_source.run(work))
    await entered.wait()
    caller.cancel()
    await asyncio.sleep(0.05)
    assert not caller.done()  # the transaction settles before the cancel is delivered
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await caller

    async def count(cur):
        await cur.execute(f'SELECT count(*) FROM "{SCHEMA}".permission_heads')
        return (await cur.fetchone())[0]

    assert await store_source.run(count) == 1


async def test_database_now_uses_one_sql_path_for_a_clock_and_the_database(
    store_source: ConnectionSource,
):
    fixed = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)

    async def work(cur):
        return await database_now(cur, lambda: fixed), await database_now(cur, None)

    given, real = await store_source.run(work)
    assert given == fixed and real > fixed


async def test_prepare_refuses_without_role_membership(
    pg_server: PgServer, new_database
):
    name = new_database(True)
    pg_server.execute(q("CREATE ROLE batten_stranger LOGIN"))
    try:
        source = ConnectionSource(
            SourceSettings(pg_server.conninfo("batten_stranger", name), SCHEMA)
        )
        with pytest.raises(ValueError, match="role membership"):
            await source.prepare(COMPONENTS)
        await source.aclose()
    finally:
        pg_server.execute(q("DROP ROLE batten_stranger"))


def test_source_settings_validate():
    for schema in ("app_data", "public", "pg_x", "batten_guard_x", "Bad", ""):
        with pytest.raises(ValueError):
            SourceSettings("host=x", schema)
    with pytest.raises(ValueError):
        SourceSettings("host=x", max_size=0)
