"""Installing and upgrading UMF tables on a hosted database as a non-superuser provisioner."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from approval_desk.cli import application
from batten.asgi import LocalIdentities
from batten.entitlements import EntitlementRow
from batten.hosting.databricks import _data_commands
from batten.tables.batch import parse_batch_tables
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables, host_material
from batten.umf_postgres.local.tables import apply_upgrade, install_tables, plan_upgrade
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from umf_access.lifecycle.catalog import CatalogError

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"


def setup(tmp_path: Path) -> tuple[Any, LocalIdentities]:
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>app</h1>")
    app = application(MODEL, assets)
    return app, LocalIdentities(app.people, max_sessions=8, ttl_seconds=60.0)


def test_install_records_the_reference_and_the_runtime_opens_it(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    app, identities = setup(tmp_path)
    with lakebase_fake.database() as name:
        with psycopg.connect(
            lakebase_fake.provisioning_dsn(name), autocommit=True
        ) as admin:
            done = install_tables(
                admin, MODEL, app.database, app.native_people, app.memberships, APP
            )
            with pytest.raises(psycopg.Error):
                install_tables(
                    admin, MODEL, app.database, app.native_people, app.memberships, APP
                )
        credentials = lakebase_fake.credentials()
        hosted = HostedConnection(
            lakebase_fake.conninfo(name, APP),
            credentials.password_sync,
            credentials.invalidate,
        )
        tables = HostedTables(hosted, MODEL, identities, os.urandom(64))
        asyncio.run(tables.open())
        assert (
            tables.metadata["reference"]["headDigest"]
            == done["reference"]["headDigest"]
        )
        asyncio.run(tables.aclose())


def test_a_refused_install_leaves_nothing_behind(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    app, _ = setup(tmp_path)

    def install(admin: Any) -> None:
        install_tables(
            admin, MODEL, app.database, app.native_people, app.memberships, APP
        )

    with lakebase_fake.database() as name:
        platform = psycopg.connect(
            lakebase_fake.admin + f" dbname={name}", autocommit=True
        )
        with (
            platform,
            psycopg.connect(
                lakebase_fake.provisioning_dsn(name), autocommit=True
            ) as admin,
        ):
            platform.execute("CREATE FUNCTION public.other() RETURNS int RETURN 1")
            with pytest.raises(CatalogError, match="external-authority-present"):
                install(admin)
            platform.execute("DROP FUNCTION public.other()")
            install(admin)


def test_entitlements_need_the_operators_grant(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The install does not let the runtime login act as the batch role (CONTRACT-035). A host
    that declares entitlements does not open until an operator does."""
    app, identities = setup(tmp_path)
    with lakebase_fake.database() as name:
        admin_dsn = lakebase_fake.provisioning_dsn(name)
        with psycopg.connect(admin_dsn, autocommit=True) as admin:
            install_tables(
                admin, MODEL, app.database, app.native_people, app.memberships, APP
            )
        credentials = lakebase_fake.credentials()
        hosted = HostedConnection(
            lakebase_fake.conninfo(name, APP),
            credentials.password_sync,
            credentials.invalidate,
        )

        batch = parse_batch_tables({"reads": ["list_requests"]})

        async def rows(declared: bool, commands: bool = False) -> list[EntitlementRow]:
            tables = HostedTables(
                hosted,
                MODEL,
                identities,
                os.urandom(64),
                batch if commands else None,
                entitlements=declared,
            )
            await tables.open()
            try:
                if not commands:  # entitlements alone run no table command
                    assert await tables.batch.execute(
                        "list_requests", {}, key=None, mutation=False
                    ) == {"error": {"code": "DENIED"}}
                return await tables.entitlement_rows(
                    "entitlements", {"reviewers"}, {"*"}
                )
            finally:
                await tables.aclose()

        with pytest.raises(ValueError, match="run tables-migrate --grant-batch"):
            asyncio.run(rows(True))

        monkeypatch.setattr(_data_commands, "provisioning_dsn", lambda data: admin_dsn)
        admitted: Any = SimpleNamespace(data=SimpleNamespace(tables=True))

        def grant(login: str, *more: str) -> int:
            argv = ["bundle", "deployment", "--login", login, "--grant-batch", *more]
            return _data_commands.tables_command(argv, lambda *_: admitted)

        for more in (
            ["--install"],
            ["--plan"],
            ["--adopt-roles"],
            ["--previous-model", "old.json"],
            ["--expected-head", "a" * 64],
        ):
            assert grant(APP, *more) == 2
            assert "--grant-batch runs alone" in capsys.readouterr().out
        with pytest.raises(ValueError, match="--grant-batch"):
            asyncio.run(rows(True))  # nothing was granted
        assert grant("absent_login") == 2  # the server's own text would name the roles
        assert "".join(capsys.readouterr()) == (
            "tables-migrate refused: batch_grant_refused (SQLSTATE 42704)\n"
        )
        assert [grant(APP), grant(APP)] == [0, 0]
        # `batch_tables` and entitlements share the one batch identity and the one grant.
        for commands in (False, True):
            assert asyncio.run(rows(True, commands)) == [
                EntitlementRow("group", "reviewers", "decide", "request", "*", "allow")
            ]
        # Without the declaration the host reads no rows, whatever the login may do, and
        # whether or not `batch_tables` gives it the batch identity.
        for commands in (False, True):
            with pytest.raises(RuntimeError, match="declares no entitlements"):
                asyncio.run(rows(False, commands))


def test_the_login_cannot_inherit_person_privileges(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    app, _ = setup(tmp_path)
    with lakebase_fake.database() as name:
        with psycopg.connect(
            lakebase_fake.provisioning_dsn(name), autocommit=True
        ) as admin:
            install_tables(
                admin, MODEL, app.database, app.native_people, app.memberships, APP
            )
        credentials = lakebase_fake.credentials()
        with psycopg.connect(
            lakebase_fake.conninfo(name, APP), password=credentials.password_sync()
        ) as db:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute("SELECT * FROM approval_app.requests")
            db.rollback()
            db.execute("SET LOCAL ROLE approval_alex")  # set, but nothing inherited


def test_host_material_is_exactly_64_bytes_and_never_echoed() -> None:
    import base64

    good = base64.urlsafe_b64encode(os.urandom(64)).decode()
    assert len(host_material(good)) == 64
    for bad in ("!!", base64.urlsafe_b64encode(b"short").decode()):
        with pytest.raises(ValueError, match="BATTEN_HOST_MATERIAL") as refused:
            host_material(bad)
        assert bad not in str(refused.value)


def test_an_upgrade_needs_the_exact_approved_digest(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    app, _ = setup(tmp_path)
    upgraded = tmp_path / "next.umf.json"
    document = json.loads(MODEL.read_text())
    table = document["modules"][0]["extensions"]["umf.tables"]["tables"][0]
    table["indexes"] = [
        {
            "id": "by_state",
            "name": "requests_by_state",
            "unique": False,
            "fields": [table["columns"][3]["field"]],
            "include": [],
        }
    ]
    upgraded.write_text(json.dumps(document))
    with lakebase_fake.database() as name:
        with psycopg.connect(
            lakebase_fake.provisioning_dsn(name), autocommit=True
        ) as admin:
            install_tables(
                admin, MODEL, app.database, app.native_people, app.memberships, APP
            )
            plan, new, head = plan_upgrade(admin, MODEL, upgraded, "002")
            with pytest.raises(ValueError, match="approved digest"):
                apply_upgrade(admin, plan, new, "0" * 64, head, APP)
            done = apply_upgrade(admin, plan, new, plan["digest"], head, APP)
            assert done["reference"]["generation"] == 2


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
