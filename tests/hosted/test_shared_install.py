"""Installing tables on the shared person role (SD-035 3.2), as an operator does with
`tables-prepare` and `tables-migrate --install`, and changing the signing key. All data is
fabricated."""

from __future__ import annotations

import json
import stat
import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import ModuleType
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks import _data_commands, _deployment
from batten.umf_postgres.local._identity_key import decode, fingerprint
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from psycopg import sql
from shared_person_model import CONFIGURATION, SCHEMA, model
from table_deployment import (
    RESOURCE,
    SUBJECTS,
    roles,
    roster,
    table_deployment,
    unseeded,
)
from test_tables_install import Operator
from umf_access.lifecycle import identity_functions, prepared
from umf_access.unified.session_sync import SyncSession
from umf_access.unified.shared_session import SharedRolePolicy
from umf_access.unified.signed_identity import IdentitySigner, IdentityStatement

pytestmark = pytest.mark.integration

SHARED = {**CONFIGURATION, "identityHostLogin": APP}
AUTHORIZATION: dict[str, object] = {
    "list_notes": roles("member"),
    "add_note": roles("member"),
}
ROBIN = IdentityStatement("person", "workspace-user:1001")
SAGE = IdentityStatement("person", "invited:" + "b" * 32)
NOTE = sql.SQL("{}.note").format(sql.Identifier(SCHEMA))


def runtime() -> ModuleType:
    """What the `umf-migration-runtime` wheel exports, from the `umf-access` modules UMF
    builds it from."""
    module = ModuleType("umf_migration_runtime")
    for name in (
        "CatalogError",
        "apply_prepared_table_migration",
        "describe_prepared_table_migration",
        "inspect_prepared_table_history",
    ):
        setattr(module, name, getattr(prepared, name))
    for name in ("write_identity_key", "remove_identity_key"):
        setattr(module, name, getattr(identity_functions, name))
    return module


class SharedOperator(Operator):
    """The operator of `Operator`, with the notebook on the shared profile: no people."""

    def __init__(
        self,
        folder: Path,
        patch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        configuration: dict[str, Any] = SHARED,
    ):
        patch.setattr(_deployment, "version", lambda _name: "0.1.0")
        patch.setitem(sys.modules, "umf_migration_runtime", runtime())
        patch.setenv("BATTEN_POSTGRES_RESOURCE", RESOURCE)
        self.folder, self.patch, self.capsys = folder, patch, capsys
        folder.mkdir(parents=True, exist_ok=True)
        source = json.dumps(model()).encode()
        self.model(1).write_bytes(source)
        release = folder / "release-1"
        members = {
            **roster(),
            "roles": [{"role": "member", "principals": list(SUBJECTS)}],
        }
        _, _, approval = table_deployment(
            release, source=source, authorization=AUTHORIZATION, people=members
        )
        self.approvals = {1: approval}
        self.configuration = self.file("configuration", 0)
        self.configuration.write_text(json.dumps(configuration))
        self.roles = self.file("roles", 0)
        self.roles.write_text(json.dumps({"people": {}, "memberships": {}}))
        self.pins: dict[str, str] = {}

    def install_shared(self, *more: str, code: int = 0) -> Any:
        if not self.file("migration", 1).exists():
            self.pins = self.prepare(1)
        pins = {
            **self.pins,
            "config-sha256": sha256(self.roles.read_bytes()).hexdigest(),
        }
        argv = ["--install", f"--config={self.roles}", *self.files(1), *more]
        return self.migrate(1, *argv, pins=pins, code=code)


class Secrets:
    """A workspace secret scope that already holds a value and refuses a new one, or takes it
    and then has the installing session cut (`accepted`), so that the commit fails."""

    def __init__(self, accepted: Callable[[], None] | None = None) -> None:
        self.held = {("scope", "key"): "operator's own"}
        self.accepted = accepted

    def put_secret(self, scope: str, key: str, *, string_value: str) -> None:
        if self.accepted is None:
            raise OSError("refused")
        self.held[scope, key] = string_value
        self.accepted()

    def delete_secret(self, scope: str, key: str) -> None:
        del self.held[scope, key]


def installed(admin: psycopg.Connection[Any]) -> bool:
    found = admin.execute("SELECT pg_catalog.to_regclass('batten_tables.installation')")
    return found.fetchone() != (None,)


def keys(admin: psycopg.Connection[Any]) -> list[str]:
    with admin.transaction():
        admin.execute(
            sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(SHARED["ownerRole"]))
        )
        query = sql.SQL("SELECT key_id FROM {}.umf_identity_keys ORDER BY 1")
        rows = admin.execute(query.format(sql.Identifier(SCHEMA))).fetchall()
    return [row[0] for row in rows]


def held_roles(admin: psycopg.Connection[Any]) -> list[tuple[str, bool, bool, bool]]:
    return admin.execute(
        "SELECT g.rolname::text, m.set_option, m.inherit_option, m.admin_option"
        " FROM pg_catalog.pg_auth_members m"
        " JOIN pg_catalog.pg_roles g ON g.oid = m.roleid"
        " JOIN pg_catalog.pg_roles l ON l.oid = m.member"
        " WHERE l.rolname = %s AND g.rolname LIKE 'notebook%%' ORDER BY 1",
        (APP,),
    ).fetchall()


@contextmanager
def operator_database(
    fake: LakebaseFake, patch: pytest.MonkeyPatch
) -> Generator[tuple[str, psycopg.Connection[Any]]]:
    with fake.database() as name:
        dsn = fake.provisioning_dsn(name)
        patch.setenv("BATTEN_PROVISION_DATABASE_URL", dsn)
        with psycopg.connect(dsn, autocommit=True) as admin:
            yield name, admin


def session(fake: LakebaseFake, name: str, key_file: Path) -> SyncSession:
    """The host's part, played here: sign each transaction with the key in the store."""
    credentials = fake.credentials()

    @contextmanager
    def connect(_identity: IdentityStatement) -> Generator[psycopg.Connection[Any]]:
        conninfo = fake.conninfo(name, APP) + f" password={credentials.password_sync()}"
        with psycopg.connect(conninfo, autocommit=True) as db:
            yield db

    key_id, key = decode(key_file.read_text())
    policy = SharedRolePolicy(
        person_role=SHARED["personRole"],
        batch_role=SHARED["batchRole"],
        schema=SCHEMA,
        signer=IdentitySigner(key_id, key),
        host_login=APP,
    )
    return SyncSession(connect, policy)


def notes(signed: SyncSession, person: IdentityStatement) -> list[str]:
    with signed.open(person) as db:
        query = sql.SQL("SELECT note_id FROM {} ORDER BY 1").format(NOTE)
        return [row[0] for row in db.execute(query)]


def add(signed: SyncSession, person: IdentityStatement, note_id: str) -> None:
    with signed.open(person, read_only=False) as db:
        db.execute(
            sql.SQL("INSERT INTO {} VALUES (%s, %s, %s)").format(NOTE),
            (note_id, person.subject, "fabricated"),
        )


def test_the_install_writes_the_key_to_both_stores_and_prints_its_fingerprint(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "host" / "identity-key"
    key_file.parent.mkdir()
    with operator_database(lakebase_fake, monkeypatch) as (name, admin):
        done = operator.install_shared(f"--identity-key-file={key_file}")
        secret = key_file.read_text()
        key_id, key = decode(secret)
        assert done["identityKey"] == {"keyId": key_id, "fingerprint": fingerprint(key)}
        assert secret.strip() not in json.dumps(done)
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        assert keys(admin) == [key_id]
        assert held_roles(admin) == [
            ("notebook_batch", True, False, False),
            ("notebook_person", True, False, False),
        ]
        signed = session(lakebase_fake, name, key_file)
        add(signed, ROBIN, "n1")
        add(signed, SAGE, "n2")
        assert notes(signed, ROBIN) == ["n1"]
        assert notes(signed, SAGE) == ["n2"]


def test_a_refused_key_leaves_no_installation(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The key goes to both stores or neither, with the installation."""
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (_, admin):
        said = operator.install_shared(code=2)
        assert "name the host's identity key store" in said
        missing = tmp_path / "absent" / "identity-key"
        said = operator.install_shared(f"--identity-key-file={missing}", code=2)
        assert "the directory does not exist" in said
        assert not installed(admin)
        secrets = Secrets()
        monkeypatch.setattr(_data_commands, "workspace_secrets", lambda: secrets)
        said = operator.install_shared("--identity-key-secret=scope/key", code=2)
        assert "secret store refused the key" in said
        assert secrets.held == {("scope", "key"): "operator's own"}
        assert not installed(admin)

        def cut() -> None:
            with psycopg.connect(lakebase_fake.admin, autocommit=True) as platform:
                platform.execute(
                    "SELECT pg_catalog.pg_terminate_backend(pid)"
                    " FROM pg_catalog.pg_stat_activity"
                    " WHERE usename = %s AND pid <> %s",
                    (admin.info.user, admin.info.backend_pid),
                )

        secrets = Secrets(cut)
        with pytest.raises(psycopg.OperationalError):
            operator.install_shared("--identity-key-secret=scope/key")
        assert secrets.held == {}
        assert not installed(admin)
        with psycopg.connect(lakebase_fake.admin, autocommit=True) as platform:
            platform.execute(
                sql.SQL("ALTER ROLE {} SET log_min_duration_statement = 0").format(
                    sql.Identifier(admin.info.user)
                )
            )
        try:
            said = operator.install_shared(f"--identity-key-file={key_file}", code=2)
        finally:
            with psycopg.connect(lakebase_fake.admin, autocommit=True) as platform:
                platform.execute(
                    sql.SQL("ALTER ROLE {} RESET log_min_duration_statement").format(
                        sql.Identifier(admin.info.user)
                    )
                )
        assert "identity-key-logged" in said
        assert not installed(admin)
        assert not key_file.exists()
        operator.install_shared(f"--identity-key-file={key_file}")
        assert installed(admin)


def test_a_shared_install_names_nobody_and_one_login(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key_file = tmp_path / "identity-key"
    store = f"--identity-key-file={key_file}"
    with operator_database(lakebase_fake, monkeypatch) as (_, admin):
        named = SharedOperator(tmp_path / "named", monkeypatch, capsys)
        named.roles.write_text(
            json.dumps({
                "people": {"user:a@example.org": "notebook_a"},
                "memberships": {},
            })
        )
        assert "names no people" in named.install_shared(store, code=2)
        other = SharedOperator(
            tmp_path / "other",
            monkeypatch,
            capsys,
            {**SHARED, "identityHostLogin": "another_login"},
        )
        assert "identityHostLogin" in other.install_shared(store, code=2)
        batch = SharedOperator(
            tmp_path / "batch",
            monkeypatch,
            capsys,
            {**SHARED, "identityBatchLogin": "batch_login"},
        )
        assert "remove identityBatchLogin" in batch.install_shared(store, code=2)
        assert not installed(admin)
        assert not key_file.exists()


def test_a_shared_install_adds_nobody_and_changes_its_key(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = SharedOperator(tmp_path, monkeypatch, capsys)
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (name, admin):
        first = operator.install_shared(f"--identity-key-file={key_file}")
        old = first["identityKey"]["keyId"]
        said = operator.migrate(
            1, "--add-person=user:ana@example.org", "--user-id=1", code=2
        )
        assert "shared_profile" in said
        said = operator.migrate(1, "--add-key", code=2)
        assert "--add-key needs --identity-key-file" in said
        said = operator.migrate(
            1, "--add-key", f"--identity-key-file={key_file}", "--plan", code=2
        )
        assert "run alone" in said
        added = operator.migrate(1, "--add-key", f"--identity-key-file={key_file}")
        new, key = decode(key_file.read_text())
        assert added == {
            "added": {"keyId": new, "fingerprint": fingerprint(key)},
            "keys": sorted([old, new]),
        }
        assert keys(admin) == sorted([old, new])
        signed = session(lakebase_fake, name, key_file)
        add(signed, ROBIN, "n1")
        assert "unknown_key" in operator.migrate(1, "--remove-key=kmissing", code=2)
        assert operator.migrate(1, f"--remove-key={old}") == {
            "removed": old,
            "keys": [new],
        }
        assert "last_key" in operator.migrate(1, f"--remove-key={new}", code=2)
        assert notes(signed, ROBIN) == ["n1"]
        missing = tmp_path / "absent" / "identity-key"
        said = operator.migrate(
            1, "--add-key", f"--identity-key-file={missing}", code=2
        )
        assert "the directory does not exist" in said
        assert keys(admin) == [new]


def test_a_per_person_install_takes_no_key(
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    operator = Operator(tmp_path, monkeypatch, capsys, unseeded())
    key_file = tmp_path / "identity-key"
    with operator_database(lakebase_fake, monkeypatch) as (_, admin):
        pins = operator.prepare(1)
        pins["config-sha256"] = sha256(operator.roles.read_bytes()).hexdigest()
        argv = ["--install", f"--config={operator.roles}", *operator.files(1)]
        said = operator.migrate(
            1, *argv, f"--identity-key-file={key_file}", pins=pins, code=2
        )
        assert "applies to a shared installation only" in said
        operator.migrate(1, *argv, pins=pins)
        said = operator.migrate(
            1, "--add-key", f"--identity-key-file={key_file}", code=2
        )
        assert "per_person_profile" in said
        assert "per_person_profile" in operator.migrate(1, "--remove-key=k1", code=2)
        said = operator.migrate(1, f"--identity-key-file={key_file}", code=2)
        assert "goes with --install or --add-key" in said
        assert installed(admin)
        assert not key_file.exists()


__all__ = ["lakebase_fake"]
