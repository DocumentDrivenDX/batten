"""Probes P1-P5 and P7 against a Lakebase database on the Databricks dev workspace.

Skipped unless `scripts/workspace_stores.py --run` set the environment. Operator-run only."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import psycopg
import pytest
from batten.postgres import ConnectionSource, SourceSettings, migrate
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore
from psycopg.conninfo import make_conninfo
from workspace_support import CONFIG, conninfo, load, setting, token

pytestmark = pytest.mark.workspace
SCHEMA = "batten_test_store"


@pytest.fixture(autouse=True)
def configured(request: pytest.FixtureRequest) -> None:
    path = request.config.getoption("--workspace-config")
    if not path:
        pytest.skip("workspace run only")
    load(path)


async def test_p1_p2_provision_as_the_workspace_identity_over_verified_tls() -> None:
    done = await migrate(
        conninfo(), SCHEMA, [setting("USER")], [COMPONENT], password=token
    )
    assert done == {"permissions": 1}
    source = ConnectionSource(SourceSettings(conninfo(), SCHEMA), password=token)
    await source.prepare([COMPONENT])

    async def work(cur):
        return cur.connection.pgconn.ssl_in_use

    assert await source.run(work) is True
    await source.aclose()


async def test_p3_p7_connections_outlive_a_token_and_prepare_nothing() -> None:
    source = ConnectionSource(
        SourceSettings(conninfo(), SCHEMA, max_lifetime_s=60), password=token
    )
    await source.prepare([COMPONENT])

    async def work(cur):
        for _ in range(7):
            await cur.execute("SELECT 1")
        await cur.execute("SELECT count(*) FROM pg_prepared_statements")
        return (await cur.fetchone())[0]

    for _ in range(8):  # more than two connection lifetimes
        assert await source.run(work) == 0
        await asyncio.sleep(20)
    await source.aclose()


async def test_the_agent_store_accepts_lakebase_and_survives_its_connections() -> None:
    """Tether checks the server's durability settings, so this is where the endpoint's profile
    is shown to be the right one. A plain PostgreSQL profile must be refused."""
    from batten.tether import agent_store, provision_agent_store
    from tether.client import Actor

    where: dict[str, Any] = {"schema": "batten_test_agent", "password": token}
    with pytest.raises(ValueError, match="unsupported_database_durability"):
        await provision_agent_store(conninfo(), runtime_role=setting("USER"), **where)
    where["lakebase_endpoint"] = setting("ENDPOINT")
    for _ in range(2):
        await provision_agent_store(conninfo(), runtime_role=setting("USER"), **where)
    async with agent_store(conninfo(), pool_size=2, **where) as agents:
        people = [Actor(id=f"person-{n}") for n in range(8)]
        assert await asyncio.gather(*map(agents.recover_owner, people)) == [()] * 8


async def test_first_call_after_restart() -> None:
    """P4: after the endpoint suspended and the script waited for it, the first run succeeds."""
    source = ConnectionSource(SourceSettings(conninfo(), SCHEMA), password=token)
    await source.prepare([COMPONENT])

    async def work(cur):
        await cur.execute("SELECT 1")
        return (await cur.fetchone())[0]

    assert await source.run(work) == 1
    await source.aclose()


async def test_p5_which_vector_extension_exists() -> None:
    source = ConnectionSource(SourceSettings(conninfo(), SCHEMA), password=token)
    await source.prepare([COMPONENT])

    async def work(cur):
        await cur.execute(
            "SELECT name FROM pg_available_extensions WHERE name IN ('vector', 'lakebase_vector')"
        )
        return [r[0] for r in await cur.fetchall()]

    found = await source.run(work)
    print("vector extensions available:", found)
    assert found
    await source.aclose()


async def test_p9_who_owns_the_vector_functions() -> None:
    """Probe: the stores migration can close pgvector's functions to PUBLIC, which UMF tables
    need, only when the identity that creates the extension owns them. Print who does; the
    extension is rolled back."""
    async with await psycopg.AsyncConnection.connect(
        make_conninfo(conninfo(), password=await token())
    ) as admin:
        for name in ("vector", "lakebase_vector"):
            try:
                async with admin.transaction(force_rollback=True):
                    await admin.execute(f"CREATE EXTENSION {name} CASCADE")
                    found = await admin.execute(
                        "SELECT e.extname, e.extowner::regrole::text, p.proowner::regrole::text,"
                        " pg_has_role(current_user, p.proowner, 'USAGE'), count(*)"
                        " FROM pg_depend d JOIN pg_proc p ON p.oid = d.objid"
                        " JOIN pg_extension e ON e.oid = d.refobjid"
                        " WHERE d.deptype = 'e' AND d.classid = 'pg_proc'::regclass"
                        " AND d.refclassid = 'pg_extension'::regclass"
                        " AND e.extname IN ('vector', 'lakebase_vector')"
                        " GROUP BY 1, 2, 3, 4"
                    )
                    for (
                        extension,
                        owner,
                        functions,
                        ours,
                        count,
                    ) in await found.fetchall():
                        print(
                            f"creating {name}: {count} functions of {extension} (owner {owner})"
                            f" belong to {functions}; this identity can close them: {ours}"
                        )
            except psycopg.Error as error:
                print(f"creating {name}: {str(error).splitlines()[0][:200]}")


async def test_the_ledger_round_trips_under_the_workspace_key() -> None:
    raw = setting("LEDGER_KEY")
    key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    source = ConnectionSource(SourceSettings(conninfo(), SCHEMA), password=token)
    store = PostgresEventStore(source, "probe", keys=LedgerKeys(key))
    assert list(await store.read(0, 10)) == []
    await source.aclose()


async def test_p8_how_many_connections_the_endpoint_takes() -> None:
    """Probe: the concurrency tests lost connections once. Print the server's limits, the
    endpoint's compute settings, and how many simultaneous connections succeed."""
    from databricks.sdk import WorkspaceClient

    client = WorkspaceClient(host=CONFIG["workspace_url"], token=CONFIG["token"])
    print(
        "endpoint:", str(client.postgres.get_endpoint(name=setting("ENDPOINT")))[:1500]
    )
    async with await psycopg.AsyncConnection.connect(
        make_conninfo(conninfo(), password=await token())
    ) as admin:
        for name in (
            "max_connections",
            "superuser_reserved_connections",
            "shared_buffers",
        ):
            row = await (await admin.execute(f"SHOW {name}")).fetchone()
            print(f"server {name}: {row[0] if row else None}")
    for count in (8, 16, 32, 64, 128):
        password = await token()

        async def one() -> str:
            try:
                async with await psycopg.AsyncConnection.connect(
                    make_conninfo(conninfo(), password=password)
                ) as conn:
                    await conn.execute("SELECT pg_sleep(1)")
                return "ok"
            except psycopg.Error as error:
                return str(error).splitlines()[0][:120]

        results = await asyncio.gather(*(one() for _ in range(count)))
        failed = [r for r in results if r != "ok"]
        print(
            f"burst of {count}: {count - len(failed)} ok; failures: {sorted(set(failed))}"
        )
        if count == 8:  # the larger bursts only probe the limit; this one must connect
            assert not failed, sorted(set(failed))
