"""The prepared worker's provisioning on a hosted database: the preflight report, role
creation and adoption, and the runtime login's membership."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import psycopg
import pytest
from batten.contracts import Actor, OperationCall
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres
from batten.umf_postgres.local.prepared import PreparedCommand
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from prepare_postgres_install import compile_install_statements

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/time-tracker/time-tracker.umf.json"
PEOPLE = {
    "user:alex@example.org": {
        "id": "1@2",
        "key": "alex",
        "email": "alex@example.org",
        "name": "Alex",
        "roles": ["member"],
    }
}


def command() -> PreparedCommand:
    return PreparedCommand(
        hashlib.sha256(b"fabricated prepared command").hexdigest(),
        {
            "physical": json.loads(MODEL.read_text()),
            "seed": [],
            "targetTable": "entries",
            "operation": "submit",
            "operations": ["submit"],
            "records": [],
            "actors": [],
            "roles": [],
            "inputs": {},
            "failureCodes": [],
            "sql": "",
        },
    )


def worker(
    tmp_path: Path, runtime: HostedConnection | None, *, entitlements: bool = False
) -> HostedWorkerPostgres:
    (tmp_path / "w.mjs").write_text("// not run")
    (tmp_path / "a.json").write_text("{}")
    manifest = command()
    return HostedWorkerPostgres(
        tmp_path / "w.mjs",
        tmp_path / "a.json",
        manifest,
        runtime,
        PEOPLE,
        ddl=tuple(compile_install_statements(manifest)),
        entitlements=entitlements,
    )


def runtime(fake: LakebaseFake, database: str) -> HostedConnection:
    return HostedConnection(
        fake.conninfo(database, APP),
        fake.credentials().password_sync,
    )


def memberships(fake: LakebaseFake, member: str) -> list[tuple[str, bool, bool]]:
    with psycopg.connect(fake.admin) as db:
        rows = db.execute(
            "SELECT g.rolname, m.inherit_option, m.set_option FROM pg_auth_members m "
            "JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles r ON r.oid = m.member "
            "WHERE r.rolname = %s AND g.rolname LIKE 'batten_guard%%' ORDER BY 1",
            (member,),
        ).fetchall()
    return [(a, b, c) for a, b, c in rows]


SESSION_ROLES = [("batten_guard_runner", False, True)]


def test_the_preflight_reports_codes_and_creates_nothing(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        report = worker(tmp_path, None).check(lakebase_fake.provisioning_dsn(name), APP)
        assert report["server_major"] == 18
        assert report["createrole"] is True and report["superuser"] is False
        assert report["databricks_superuser"] is False
        assert report["database_create"] is True and report["databricks_auth"] is False
        assert report["create_role"] == "ok"
        assert set(report["guard_roles"].values()) == {"absent"}
        assert report["runtime_role"] == "present"
        with psycopg.connect(lakebase_fake.admin) as db:
            roles = {r for (r,) in db.execute("SELECT rolname FROM pg_roles")}
        assert not roles & {"batten_guard_owner", "batten_preflight_probe"}


def test_provisioning_creates_the_roles_and_a_non_inheriting_membership(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        provider = worker(tmp_path, runtime(lakebase_fake, name))
        provider.provision(dsn, APP, seed=False)
        assert memberships(lakebase_fake, APP) == SESSION_ROLES
        assert set(provider.check(dsn, APP)["guard_roles"].values()) == {"exact"}


def test_only_a_release_with_entitlements_gets_the_batch_role(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        provider = worker(tmp_path, None, entitlements=True)
        provider.provision(dsn, APP, seed=False)
        assert memberships(lakebase_fake, APP) == [
            ("batten_guard_batch", False, True),
            *SESSION_ROLES,
        ]
        # A database holds one release, so a second run changes nothing.
        with pytest.raises(psycopg.errors.DuplicateObject):
            provider.provision(dsn, APP, seed=False)
        with pytest.raises(psycopg.errors.DuplicateSchema):
            provider.provision(dsn, APP, seed=False, adopt_roles=True)


def test_adopted_roles_are_verified_not_created(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        with psycopg.connect(dsn, autocommit=True) as db:
            for role in ("owner", "runner", "batch"):
                db.execute(f"CREATE ROLE batten_guard_{role} NOLOGIN")
        worker(tmp_path, None).provision(dsn, APP, seed=False, adopt_roles=True)
        assert memberships(lakebase_fake, APP) == SESSION_ROLES


def test_an_adopted_role_with_extra_attributes_is_refused(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        dsn = lakebase_fake.provisioning_dsn(name)
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute("CREATE ROLE batten_guard_owner NOLOGIN")
            db.execute("CREATE ROLE batten_guard_runner LOGIN")
            db.execute("CREATE ROLE batten_guard_batch NOLOGIN")
        with pytest.raises(ValueError, match="adopted guard role"):
            worker(tmp_path, None).provision(dsn, APP, seed=False, adopt_roles=True)


def test_adopting_missing_roles_is_refused(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        with pytest.raises(ValueError, match="adopted guard role"):
            worker(tmp_path, None).provision(
                lakebase_fake.provisioning_dsn(name), APP, seed=False, adopt_roles=True
            )


async def test_the_runtime_checks_its_installation_over_tls(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as name:
        provider = worker(tmp_path, runtime(lakebase_fake, name))
        provider.provision(lakebase_fake.provisioning_dsn(name), APP, seed=False)
        await provider.prepare()
        other = provider.command
        provider.command = PreparedCommand("0" * 64, other.value)
        with pytest.raises(ValueError, match="pin differs"):
            await provider.prepare()


async def test_an_unreachable_database_is_unavailable_even_for_a_write(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    """Nothing was sent, so the outcome is not ambiguous."""
    with lakebase_fake.database() as name:
        hosted = runtime(lakebase_fake, name)
        provider = worker(tmp_path, hosted)
        provider.command.value["actors"] = [{"id": "user:alex@example.org"}]
        lakebase_fake.suspend(refuse=10)
        try:
            call = OperationCall(
                "submit", {}, Actor("user:alex@example.org"), "key-1", "invoke"
            )
            outcome = await provider.invoke(call)
        finally:
            lakebase_fake.proxy.refuse = 0
        assert (outcome.status, outcome.code) == ("unavailable", "provider_unconfirmed")


def test_a_statement_failure_after_connecting_stays_uncertain(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    """The role is not provisioned, so `SET LOCAL ROLE` fails after the session exists."""
    with lakebase_fake.database() as name:
        provider = worker(tmp_path, runtime(lakebase_fake, name))
        call = OperationCall(
            "submit", {}, Actor("user:alex@example.org"), "k", "invoke"
        )
        outcome: Any = provider._execute_app(call, False)
        assert (outcome.status, outcome.code) == ("uncertain", "provider_unconfirmed")


__all__ = ["lakebase_fake"]  # the fixture, imported from hosted_fixtures
