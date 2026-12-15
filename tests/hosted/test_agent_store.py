"""The agent session store on a hosted database: a password for every connection, its place in the
provisioning run, and a server that reports Lakebase's durability settings."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from approval_desk.cli import application
from batten.hosting.databricks._agent_store import opened_agent_store
from batten.hosting.databricks._relational import PREPARED_LAKEBASE, DataBinding
from batten.hosting.databricks._stores import provision_stores, store_family
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.lakebase import LakebasePin
from batten.tether import agent_store, provision_agent_store
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local.tables import install_tables
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, ENDPOINT, PROVISIONER, LakebaseFake
from psycopg import sql
from tether.client import Actor

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
CLIENT_ID = "3f0c2a9e-0000-4000-8000-00000000c0de"  # fabricated


def deployment(fake: LakebaseFake, database: str, agent: str | None) -> Any:
    return SimpleNamespace(
        stores=StoresPlan("batten_store", ("permissions",), agent_schema=agent),
        data=DataBinding(PREPARED_LAKEBASE, LakebasePin(fake.host, database, ENDPOINT)),
        artifact=SimpleNamespace(id="example.app"),
    )


def runtime(fake: LakebaseFake, database: str) -> HostedConnection:
    credentials = fake.credentials()
    return HostedConnection(
        fake.conninfo(database, APP), credentials.password_sync, credentials.invalidate
    )


def agent_schema(fake: LakebaseFake, database: str) -> object:
    with psycopg.connect(fake.admin + f" dbname={database}") as db:
        row = db.execute("SELECT to_regnamespace('batten_agent')::text").fetchone()
    assert row is not None
    return row[0]


async def test_one_run_makes_both_schemas_and_the_host_survives_an_expired_password(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name, lakebase_fake.provisioner() as credentials:
        admin = HostedConnection(
            lakebase_fake.conninfo(name, PROVISIONER), credentials.password_sync
        )
        target = deployment(lakebase_fake, name, "batten_agent")
        for _ in range(2):  # a second run changes nothing
            assert await provision_stores(target, admin, [APP]) == {"permissions": 1}
        hosted = runtime(lakebase_fake, name)
        async with (
            store_family(target, hosted.conninfo, hosted.async_password) as family,
            opened_agent_store(target, hosted, 2) as agents,
        ):
            assert family is not None and agents is not None
            assert await agents.recover_owner(Actor(id="ana")) == ()
            # The token ages out and every open connection ends.
            assert hosted.invalidate is not None
            hosted.invalidate()
            lakebase_fake.mint(ENDPOINT)
            lakebase_fake.suspend(refuse=0)
            assert await agents.recover_owner(Actor(id="ana")) == ()


async def test_the_pool_never_holds_more_than_its_share(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        target = deployment(lakebase_fake, name, "batten_agent")
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        await provision_stores(target, admin, [APP])
        most, done = 0, asyncio.Event()

        async def watch() -> None:
            nonlocal most
            async with await psycopg.AsyncConnection.connect(
                lakebase_fake.admin, autocommit=True
            ) as db:
                while not done.is_set():
                    row = await (
                        await db.execute(
                            "SELECT count(*) FROM pg_stat_activity"
                            " WHERE application_name = 'batten.agent' AND datname = %s",
                            (name,),
                        )
                    ).fetchone()
                    assert row is not None
                    most = max(most, int(row[0]))

        async with opened_agent_store(
            target, runtime(lakebase_fake, name), 2
        ) as agents:
            assert agents is not None
            watcher = asyncio.create_task(watch())
            owners = [Actor(id=f"person-{n}") for n in range(20)]
            try:
                found = await asyncio.gather(*map(agents.recover_owner, owners))
            finally:
                done.set()
            await watcher
    assert found == [()] * 20
    assert 1 <= most <= 2


async def test_a_deployment_without_an_agent_schema_gets_no_store(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        target = deployment(lakebase_fake, name, None)
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        await provision_stores(target, admin, [APP])
        assert agent_schema(lakebase_fake, name) is None
        async with opened_agent_store(target, runtime(lakebase_fake, name), 2) as none:
            assert none is None


async def test_the_host_refuses_a_schema_nobody_provisioned(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        target = deployment(lakebase_fake, name, "batten_agent")
        with pytest.raises(ValueError, match="^agent store refused: "):
            async with opened_agent_store(target, runtime(lakebase_fake, name), 2):
                pass
        assert agent_schema(lakebase_fake, name) is None


async def test_lakebase_durability_is_accepted_only_when_the_endpoint_is_named(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        with pytest.raises(ValueError, match="unsupported_database_durability"):
            await provision_agent_store(dsn, runtime_role=APP)
        await provision_agent_store(dsn, runtime_role=APP, lakebase_endpoint=ENDPOINT)


async def test_the_runtime_role_may_be_an_app_client_id(
    lakebase_fake: LakebaseFake,
) -> None:
    """A Databricks App logs in as a role named for its client ID."""
    with lakebase_fake.database() as name:
        with psycopg.connect(lakebase_fake.admin, autocommit=True) as db:
            db.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'fabricated'").format(
                    sql.Identifier(CLIENT_ID)
                )
            )
        await provision_agent_store(
            lakebase_fake.provisioning_dsn(name),
            runtime_role=CLIENT_ID,
            lakebase_endpoint=ENDPOINT,
        )
        async with agent_store(
            lakebase_fake.conninfo(name, CLIENT_ID) + " password=fabricated",
            lakebase_endpoint=ENDPOINT,
        ) as agents:
            assert await agents.recover_owner(Actor(id="ana")) == ()


async def test_an_application_installs_beside_both_batten_schemas(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    (tmp_path / "index.html").write_text("<h1>app</h1>")
    app = application(MODEL, tmp_path)
    with lakebase_fake.database() as name:
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        target = deployment(lakebase_fake, name, "batten_agent")
        await provision_stores(target, admin, [APP])
        with psycopg.connect(admin.conninfo, autocommit=True) as db:
            install_tables(
                db, MODEL, app.database, app.native_people, app.memberships, APP
            )
        async with opened_agent_store(
            target, runtime(lakebase_fake, name), 2
        ) as agents:
            assert agents is not None


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
