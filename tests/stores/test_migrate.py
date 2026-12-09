"""The migration runner and `prepare`, against a real PostgreSQL 18."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import psycopg
import pytest
from batten.postgres import (
    Component,
    ConnectionSource,
    Grant,
    Migration,
    SourceSettings,
    migrate,
)
from pgsupport import COMPONENTS, LOGIN, PROVISIONER, SCHEMA, PgServer, q

pytestmark = pytest.mark.integration

THING = Migration(
    1,
    ('CREATE TABLE {schema}.thing (id text COLLATE "C" PRIMARY KEY, n int NOT NULL)',),
    (Grant("thing", ("SELECT", "INSERT")),),
    additive=False,
)
LOG = Migration(
    2,
    ('CREATE TABLE {schema}.thing_log (id text COLLATE "C" PRIMARY KEY)',),
    (),
    additive=True,
    append_only=("thing_log",),
)


def things(*migrations: Migration) -> Component:
    return Component("things", migrations)


INSTALLED = {
    **{c.name: max(m.version for m in c.migrations) for c in COMPONENTS},
    "things": 1,
}


def rows(pg_server: PgServer, database: str, query: str, user: str = "postgres"):
    with psycopg.connect(pg_server.conninfo(user, database)) as conn:
        return conn.execute(q(query)).fetchall()


async def test_the_provisioner_without_superuser_installs_roles_schema_and_grants(
    pg_server: PgServer, new_database
):
    name = new_database(False)
    done = await migrate(
        pg_server.conninfo(PROVISIONER, name),
        SCHEMA,
        [LOGIN],
        [*COMPONENTS, things(THING)],
    )
    assert done == INSTALLED
    flags = rows(
        pg_server,
        name,
        "SELECT rolname, rolsuper, rolcanlogin, rolcreaterole FROM pg_roles"
        f" WHERE rolname IN ('{SCHEMA}_owner', '{SCHEMA}_runtime') ORDER BY 1",
    )
    assert flags == [
        (f"{SCHEMA}_owner", False, False, False),
        (f"{SCHEMA}_runtime", False, False, False),
    ]
    source = ConnectionSource(SourceSettings(pg_server.conninfo(LOGIN, name), SCHEMA))
    await source.prepare([*COMPONENTS, things(THING)])

    async def insert(cur):
        await cur.execute(q(f"INSERT INTO \"{SCHEMA}\".thing VALUES ('a', 1)"))
        await cur.execute(q(f'SELECT n FROM "{SCHEMA}".thing'))
        return await cur.fetchall()

    assert await source.run(insert) == [(1,)]
    await source.aclose()


async def test_migrate_is_idempotent_and_concurrent_runs_serialize(
    pg_server: PgServer, new_database
):
    name = new_database(False)
    admin = pg_server.conninfo(PROVISIONER, name)
    runs = await asyncio.gather(
        *(
            migrate(admin, SCHEMA, [LOGIN], [*COMPONENTS, things(THING)])
            for _ in range(3)
        )
    )
    assert all(r == INSTALLED for r in runs)
    count = rows(pg_server, name, f'SELECT count(*) FROM "{SCHEMA}".store_migrations')
    assert count == [(sum(INSTALLED.values()),)]


async def test_adopted_roles_must_exist_and_have_no_privileges(
    pg_server: PgServer, new_database
):
    schema = "adopted"
    name = new_database(False)
    admin = pg_server.conninfo(PROVISIONER, name)
    with pytest.raises(ValueError, match="store role missing"):
        await migrate(admin, schema, [LOGIN], COMPONENTS, adopt_roles=True)
    pg_server.execute(q(f'CREATE ROLE "{schema}_owner" NOLOGIN'))
    pg_server.execute(q(f'CREATE ROLE "{schema}_runtime" NOLOGIN CREATEDB'))
    with pytest.raises(ValueError, match="unsupported attributes"):
        await migrate(admin, schema, [LOGIN], COMPONENTS, adopt_roles=True)
    with pytest.raises(ValueError, match="unsupported attributes"):
        await migrate(admin, schema, [LOGIN], COMPONENTS)
    pg_server.execute(q(f'ALTER ROLE "{schema}_runtime" NOCREATEDB'))
    for role in ("owner", "runtime"):
        pg_server.execute(
            q(f'GRANT "{schema}_{role}" TO "{PROVISIONER}" WITH ADMIN TRUE')
        )
    assert await migrate(admin, schema, [LOGIN], COMPONENTS, adopt_roles=True)


async def test_prepare_refuses_missing_changed_and_non_additive_newer(
    pg_server: PgServer, new_database
):
    name = new_database(False)
    admin = pg_server.conninfo(PROVISIONER, name)
    runtime = pg_server.conninfo(LOGIN, name)
    await migrate(admin, SCHEMA, [LOGIN], [*COMPONENTS, things(THING)])

    async def prepare(*components: Component) -> None:
        source = ConnectionSource(SourceSettings(runtime, SCHEMA))
        try:
            await source.prepare(components)
        finally:
            await source.aclose()

    await prepare(*COMPONENTS, things(THING))
    with pytest.raises(ValueError, match="migration required: things"):
        await prepare(*COMPONENTS, things(THING, LOG))
    with pytest.raises(ValueError, match="migration differs: things"):
        await prepare(things(replace(THING, additive=True)))
    # A newer additive version is accepted by code that does not know it ...
    await migrate(admin, SCHEMA, [LOGIN], [*COMPONENTS, things(THING, LOG)])
    await prepare(*COMPONENTS, things(THING))
    # ... a newer non-additive one is not.
    breaking = Migration(
        3, ("ALTER TABLE {schema}.thing ADD COLUMN extra text",), (), additive=False
    )
    await migrate(admin, SCHEMA, [LOGIN], [*COMPONENTS, things(THING, LOG, breaking)])
    with pytest.raises(ValueError, match="not additive: things"):
        await prepare(*COMPONENTS, things(THING))
    with pytest.raises(ValueError, match="migration differs"):
        await migrate(
            admin, SCHEMA, [LOGIN], [things(replace(THING, statements=("SELECT 1",)))]
        )


async def test_append_only_tables_refuse_change_even_for_the_owner_role(
    pg_server: PgServer, new_database
):
    name = new_database(False)
    await migrate(
        pg_server.conninfo(PROVISIONER, name), SCHEMA, [LOGIN], [things(THING, LOG)]
    )
    source = ConnectionSource(SourceSettings(pg_server.conninfo(LOGIN, name), SCHEMA))
    await source.prepare([things(THING, LOG)])
    table = f'"{SCHEMA}".thing_log'

    async def insert(cur):
        await cur.execute(q(f"INSERT INTO {table} VALUES ('a')"))

    await source.run(insert)
    for statement in (
        f"UPDATE {table} SET id = 'b'",
        f"DELETE FROM {table}",
        f"TRUNCATE {table}",
    ):

        async def change(cur, statement=statement):
            await cur.execute(q(statement))

        with pytest.raises(Exception):
            await source.run(change, retry=False)
    with pytest.raises(psycopg.errors.RestrictViolation):
        with psycopg.connect(pg_server.conninfo("postgres", name)) as conn:
            conn.execute(q(f'SET ROLE "{SCHEMA}_owner"'))
            conn.execute(q(f"DELETE FROM {table}"))
    await source.aclose()


async def test_the_runtime_role_cannot_reach_other_schemas(
    pg_server: PgServer, new_database
):
    name = new_database(True)
    pg_server.execute(
        q("CREATE SCHEMA app_data; CREATE TABLE app_data.secret (x int)"), name
    )
    source = ConnectionSource(SourceSettings(pg_server.conninfo(LOGIN, name), SCHEMA))
    await source.prepare(COMPONENTS)

    async def read(cur):
        await cur.execute(q("SELECT * FROM app_data.secret"))

    from batten.postgres import StoreUnavailable

    with pytest.raises(StoreUnavailable):
        await source.run(read)
    await source.aclose()
