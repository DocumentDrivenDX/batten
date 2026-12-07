"""Privilege isolation on a shared database, and collation parity with SQLite."""

from __future__ import annotations

import sqlite3

import psycopg
import pytest
from batten.postgres import ConnectionSource, StoreUnavailable
from pgsupport import LOGIN, SCHEMA, PgServer, q

pytestmark = pytest.mark.integration
GUARD = "batten_guard_probe_runner"


async def test_the_runtime_role_cannot_read_the_application_or_guard_schemas(
    pg_server: PgServer, new_database, store_source: ConnectionSource
):
    name = new_database(True)
    pg_server.execute(
        q(
            "CREATE SCHEMA app_data; CREATE TABLE app_data.t (x int);"
            " CREATE SCHEMA batten_guard; CREATE TABLE batten_guard.t (x int)"
        ),
        name,
    )
    from batten.postgres import SourceSettings
    from pgsupport import COMPONENTS

    source = ConnectionSource(SourceSettings(pg_server.conninfo(LOGIN, name), SCHEMA))
    await source.prepare(COMPONENTS)
    for table in ("app_data.t", "batten_guard.t"):

        async def read(cur, table=table):
            await cur.execute(q(f"SELECT * FROM {table}"))

        with pytest.raises(StoreUnavailable):
            await source.run(read, retry=False)
    await source.aclose()


async def test_the_guard_role_cannot_read_the_store_schema(
    pg_server: PgServer, new_database
):
    name = new_database(True)
    pg_server.execute(q(f"CREATE ROLE {GUARD} NOLOGIN"))
    try:
        pg_server.execute(q(f'GRANT {GUARD} TO "{LOGIN}"'))
        with psycopg.connect(pg_server.conninfo(LOGIN, name)) as conn:
            conn.execute(q(f"SET ROLE {GUARD}"))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(q(f'SELECT * FROM "{SCHEMA}".permission_events'))
            conn.rollback()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(q(f'SELECT * FROM "{SCHEMA}".store_migrations'))
    finally:
        pg_server.execute(q(f"DROP ROLE {GUARD}"))


async def test_text_keys_order_like_sqlite_binary_order(
    store_source: ConnectionSource,
):
    ids = ["a", "B", "_", "é", "Z", "10", "9", "ab", "A"]

    async def load(cur):
        for ident in ids:
            await cur.execute(
                q(
                    f'INSERT INTO "{SCHEMA}".permission_heads'
                    " (ledger, seq, hash, key_id, mac) VALUES (%s, 0, '', 'k', 'm')"
                ),
                (ident,),
            )
        await cur.execute(
            q(f'SELECT ledger FROM "{SCHEMA}".permission_heads ORDER BY ledger')
        )
        return [r[0] for r in await cur.fetchall()]

    ordered = await store_source.run(load)
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO t VALUES (?)", [(i,) for i in ids])
        expected = [r[0] for r in db.execute("SELECT id FROM t ORDER BY id")]
    assert ordered == expected
