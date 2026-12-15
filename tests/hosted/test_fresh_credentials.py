"""Every path to a hosted database asks for a password when it connects, one provisioning
run makes every schema, and open connections stay under the limit."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from approval_desk.cli import application
from batten.hosting.databricks import _data_commands
from batten.hosting.databricks._relational import (
    PREPARED_LAKEBASE,
    DataBinding,
    provisioning_connection,
)
from batten.hosting.databricks._stores import provision_stores
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.hosting.databricks.approval import Approvers, create_approval_app
from batten.lakebase import LakebasePin
from batten.postgres.permissions import LedgerKeys
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local.tables import install_tables
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, ENDPOINT, PROVISIONER, LakebaseFake
from psycopg import sql

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
HOST = "approvals.example.cloud.databricks.com"
PERSON = {
    "x-forwarded-email": "ana@example.com",
    "x-forwarded-user": "11@22",
    "x-forwarded-host": HOST,
}


def deployment(*components: str) -> Any:
    return SimpleNamespace(
        stores=StoresPlan("batten_store", components or ("permissions",)),
        data=DataBinding(),
        artifact=SimpleNamespace(id="example.app"),
    )


def runtime(fake: LakebaseFake, database: str, **options: Any) -> HostedConnection:
    credentials = fake.credentials()
    return HostedConnection(
        fake.conninfo(database, APP),
        credentials.password_sync,
        credentials.invalidate,
        **options,
    )


def administrator(fake: LakebaseFake, database: str) -> HostedConnection:
    return HostedConnection(fake.provisioning_dsn(database))


async def test_the_approval_app_reaches_its_ledger_after_its_password_expires(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        await provision_stores(deployment(), administrator(lakebase_fake, name), [APP])
        approvers = Approvers({
            "user:ana@example.com": {"id": "11@22", "roles": ["operator"]}
        })
        hosted = runtime(lakebase_fake, name)
        app = create_approval_app(
            approvers, hosted, f"https://{HOST}", tmp_path, LedgerKeys(b"k" * 32)
        )
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=transport, base_url=f"https://{HOST}", headers=PERSON
            ) as client,
        ):
            assert (await client.get("/api/requests")).status_code == 200
            # The token ages out and every open connection ends: the pool must log in again.
            assert hosted.invalidate is not None
            hosted.invalidate()
            lakebase_fake.mint(ENDPOINT)
            lakebase_fake.suspend(refuse=0)
            assert (await client.get("/api/requests")).status_code == 200


async def test_provisioning_logs_in_with_minted_passwords(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name, lakebase_fake.provisioner() as credentials:
        admin = HostedConnection(
            lakebase_fake.conninfo(name, PROVISIONER), credentials.password_sync
        )
        assert await provision_stores(deployment(), admin, [APP]) == {"permissions": 1}
        credentials.invalidate()
        assert await provision_stores(deployment(), admin, [APP]) == {"permissions": 1}


def public_functions(fake: LakebaseFake, database: str) -> list[str]:
    """Functions of `batten_store` that PUBLIC may execute, extension functions excluded."""
    with psycopg.connect(fake.admin + f" dbname={database}") as db:
        rows = db.execute(
            "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
            " CROSS JOIN LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a"
            " WHERE n.nspname = 'batten_store' AND a.grantee = 0 AND NOT EXISTS (SELECT 1"
            " FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')"
        ).fetchall()
    return [r[0] for r in rows]


async def test_the_stores_and_an_application_installed_by_umf_share_one_database(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    """UMF refuses to install beside a function PUBLIC may execute, so this fails without the
    revoke, for a new schema and for one an older release installed."""
    (tmp_path / "index.html").write_text("<h1>app</h1>")
    app = application(MODEL, tmp_path)
    with lakebase_fake.database() as name:
        admin = administrator(lakebase_fake, name)
        await provision_stores(deployment("permissions", "messaging"), admin, [APP])
        assert public_functions(lakebase_fake, name) == []
        with psycopg.connect(admin.conninfo, autocommit=True) as db:
            db.execute("CREATE SCHEMA fixture_app")
            db.execute("CREATE TABLE fixture_app.notes (id text PRIMARY KEY)")
            db.execute(sql.SQL("SET ROLE batten_store_owner"))
            db.execute(
                "GRANT EXECUTE ON FUNCTION batten_store.store_refuse_change() TO PUBLIC"
            )
        assert public_functions(lakebase_fake, name) == ["store_refuse_change"]
        await provision_stores(deployment("permissions", "messaging"), admin, [APP])
        assert public_functions(lakebase_fake, name) == []
        with psycopg.connect(admin.conninfo, autocommit=True) as db:
            install_tables(
                db, MODEL, app.database, app.native_people, app.memberships, APP
            )


async def test_the_append_only_rule_holds_without_public_execute(
    lakebase_fake: LakebaseFake,
) -> None:
    with lakebase_fake.database() as name:
        admin = administrator(lakebase_fake, name)
        await provision_stores(deployment(), admin, [APP])
        with psycopg.connect(
            lakebase_fake.admin + f" dbname={name}", autocommit=True
        ) as db:
            with pytest.raises(psycopg.errors.RestrictViolation):
                db.execute("TRUNCATE batten_store.permission_events")


async def test_concurrent_table_calls_never_exceed_the_limit_and_all_finish(
    lakebase_fake: LakebaseFake,
) -> None:
    limit, most = 3, 0
    with lakebase_fake.database() as name:
        hosted = runtime(lakebase_fake, name, max_concurrent=limit)

        async def call(n: int) -> int:
            nonlocal most
            async with hosted.asession(application_name="batten.test") as db:
                row = await (
                    await db.execute(
                        "SELECT count(*), pg_sleep(0.02) FROM pg_stat_activity"
                        " WHERE application_name = 'batten.test'"
                    )
                ).fetchone()
                assert row is not None
                most = max(most, int(row[0]))
            return n

        done = await asyncio.wait_for(asyncio.gather(*map(call, range(15))), 60)
    assert done == list(range(15))
    assert 1 < most <= limit + 1  # a closed session can linger in the view for a moment


class Steps:
    """Stands in for the prepared worker; records the order and whether each DSN logs in."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def _login(self, step: str, dsn: str) -> None:
        with psycopg.connect(dsn) as db:
            db.execute("SELECT 1")
            stores = db.execute("SELECT to_regnamespace('batten_store')").fetchone()
        self.ran.append(f"{step}:{'after' if stores != (None,) else 'before'}-stores")

    def provision(self, dsn: str, role: str, **_: object) -> None:
        self._login("application", dsn)

    def link_outbox(self, dsn: str) -> None:
        self._login("link", dsn)


def test_one_provisioning_run_makes_every_schema_in_order(
    lakebase_fake: LakebaseFake, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = Steps()

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Steps, None]]:
        yield steps, None

    monkeypatch.setattr(_data_commands, "stage", stage)
    args = argparse.Namespace(
        provision=APP,
        check=False,
        adopt_roles=False,
        seed_fixtures=False,
        create_login_role=None,
    )
    with lakebase_fake.database() as name, lakebase_fake.provisioner() as credentials:
        pin = LakebasePin(lakebase_fake.host, name, ENDPOINT)
        target = deployment()
        target.data = DataBinding(PREPARED_LAKEBASE, pin)
        env = {
            "BATTEN_PROVISION_USER": PROVISIONER,
            "BATTEN_LAKEBASE_CA_FILE": str(lakebase_fake.ca),
            "PGPORT": str(lakebase_fake.proxy.port),
        }
        monkeypatch.setattr(
            _data_commands,
            "provisioning_connection",
            lambda binding: provisioning_connection(
                binding, env, credentials=credentials
            ),
        )
        _data_commands.provision_command(target, args)
    assert steps.ran == ["application:before-stores", "link:after-stores"]


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
