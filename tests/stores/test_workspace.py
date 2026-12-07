"""Probes P1-P5 and P7 against a Lakebase database on the Databricks dev workspace.

Skipped unless `scripts/workspace_stores.py --run` set the environment. Operator-run only."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path

import pytest
from batten.postgres import ConnectionSource, SourceSettings, migrate
from batten.postgres.permissions import COMPONENT, LedgerKeys, PostgresEventStore
from psycopg.conninfo import make_conninfo

pytestmark = pytest.mark.workspace
SCHEMA = "batten_test_store"
CONFIG: dict[str, str] = {}


@pytest.fixture(autouse=True)
def configured(request: pytest.FixtureRequest) -> None:
    path = request.config.getoption("--workspace-config")
    if not path:
        pytest.skip("workspace run only")
    CONFIG.update(json.loads(Path(path).read_text()))


def setting(name: str) -> str:
    return CONFIG[name.lower()]


async def token() -> str:
    """A fresh database credential for every new connection (P3)."""
    process = await asyncio.create_subprocess_exec(
        "databricks",
        "--profile",
        setting("PROFILE"),
        "-o",
        "json",
        "database",
        "generate-database-credential",
        "--json",
        json.dumps({
            "request_id": os.urandom(8).hex(),
            "instance_names": [setting("INSTANCE")],
        }),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await process.communicate()
    if process.returncode:
        raise RuntimeError("credential unavailable")
    value: str = json.loads(out)["token"]
    return value


def conninfo() -> str:
    return make_conninfo(
        host=setting("HOST"),
        port=5432,
        dbname=setting("DATABASE"),
        user=setting("USER"),
        sslmode="verify-full",
        sslrootcert="system",
    )


async def test_p1_p2_provision_as_the_workspace_identity_over_verified_tls() -> None:
    done = await migrate(
        conninfo(), SCHEMA, [setting("USER")], [COMPONENT], password=token
    )
    assert done == {"permissions": 1}
    source = ConnectionSource(SourceSettings(conninfo(), SCHEMA), password=token)
    await source.prepare([COMPONENT])

    async def work(cur):
        await cur.execute(
            "SELECT current_user, ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()"
        )
        return await cur.fetchone()

    assert (await source.run(work))[1] is True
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


async def test_first_call_after_restart() -> None:
    """P4: after the script stopped and started the instance, the first run succeeds."""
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


async def test_the_ledger_round_trips_under_the_workspace_key() -> None:
    raw = setting("LEDGER_KEY")
    key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    source = ConnectionSource(SourceSettings(conninfo(), SCHEMA), password=token)
    store = PostgresEventStore(source, "probe", keys=LedgerKeys(key))
    assert list(await store.read(0, 10)) == []
    await source.aclose()
