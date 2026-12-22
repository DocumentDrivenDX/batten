"""Re-admitting a prepared release on a hosted database whose tables are unchanged (SD-024)."""

from __future__ import annotations

import hashlib
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from batten.hosting.databricks._relational import DataBinding
from batten.hosting.databricks._stores import provision_stores
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.postgres.messaging import StageTarget
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local import _hosted_readmit
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres, Installed
from batten.umf_postgres.local.prepared import PreparedCommand, tables_digest
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, PROVISIONER, LakebaseFake
from psycopg import sql

pytestmark = pytest.mark.integration

DDL = (
    "CREATE TABLE app_data.sharing (id text PRIMARY KEY, version integer NOT NULL)",
    "GRANT USAGE ON SCHEMA app_data TO batten_guard_runner",
    "GRANT SELECT ON app_data.sharing TO batten_guard_runner",
)
WIDER = (
    "CREATE TABLE app_data.sharing (id text PRIMARY KEY, version integer, note text)",
    *DDL[1:],
)
CHANNELS = {
    "sent": {
        "resource": "sent",
        "mode": "queue",
        "subscriptions": ["work"],
        "profile": "json",
    }
}
OUTBOX = StageTarget("batten_store", "example.app")


class Store:
    """One database, and the releases an operator pins on it."""

    def __init__(self, fake: LakebaseFake, name: str, root: Path) -> None:
        self.fake, self.name, self.root = fake, name, root
        self.dsn = fake.provisioning_dsn(name)

    def release(
        self,
        label: str,
        *,
        ddl: tuple[str, ...] = DDL,
        multi: bool = True,
        entitlements: bool = False,
        emits: bool = False,
        stores: bool = False,
    ) -> HostedWorkerPostgres:
        value = {
            "format": f"umf.app.local-postgres/{2 if multi else 1}",
            "records": [],
            "operations": [],
            "actors": [],
            "seed": [],
            **({"channels": CHANNELS} if emits else {}),
        }
        credentials = self.fake.credentials()
        return HostedWorkerPostgres(
            self.root / "worker.mjs",
            self.root / "source.json",
            PreparedCommand(digest(label), value),
            HostedConnection(
                self.fake.conninfo(self.name, APP), credentials.password_sync
            ),
            {},
            OUTBOX if emits or stores else None,
            ddl=ddl,
            entitlements=entitlements,
        )

    def provision(self, label: str, **options: Any) -> HostedWorkerPostgres:
        made = self.release(label, **options)
        made.provision(self.dsn, APP, seed=False)
        self.run("INSERT INTO app_data.sharing (id, version) VALUES ('kept', 7)")
        self.run("INSERT INTO batten_guard.receipts (key, binding) VALUES ('k', 'b')")
        return made

    def run(self, statement: str) -> None:
        with psycopg.connect(self.dsn) as db:
            db.execute(statement.encode())

    def read(self, statement: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.dsn) as db:
            return db.execute(statement.encode()).fetchall()

    def pin(self) -> tuple[Any, ...]:
        return self.read("SELECT digest, tables_digest FROM batten_guard.installation")[
            0
        ]

    def kept(self) -> bool:
        return self.read("SELECT id, version FROM app_data.sharing") == [
            ("kept", 7)
        ] and self.read("SELECT key FROM batten_guard.receipts") == [("k",)]

    def older_pin(self) -> None:
        """The pin as a Batten before SD-024 made it."""
        self.run("ALTER TABLE batten_guard.installation DROP COLUMN tables_digest")

    def batch(self) -> bool:
        return self.read(
            "SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid"
            " JOIN pg_roles r ON r.oid = m.member"
            f" WHERE g.rolname = 'batten_guard_batch' AND r.rolname = '{APP}'"
        ) != [(0,)]


def digest(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


@pytest.fixture
def store(lakebase_fake: LakebaseFake, tmp_path: Path) -> Generator[Store]:
    with lakebase_fake.database() as name:
        yield Store(lakebase_fake, name, tmp_path)


async def test_a_release_with_the_same_tables_keeps_the_store(store: Store) -> None:
    old = store.provision("old")
    new = store.release("new")
    with pytest.raises(ValueError, match="pin differs"):
        await new.prepare()
    found = new.pin_release(store.dsn, APP)
    assert found == {
        "status": "readmitted",
        "previous": digest("old"),
        "release": digest("new"),
        "tables": tables_digest(DDL),
        "left_over": [],
        "check": False,
    }
    await new.prepare()
    with pytest.raises(ValueError, match="pin differs"):
        await old.prepare()
    assert store.kept()
    assert store.read(
        "SELECT by, previous, digest, tables_digest FROM batten_guard.installation_history"
    ) == [(PROVISIONER, digest("old"), digest("new"), tables_digest(DDL))]
    again = new.pin_release(store.dsn, APP)
    assert again["status"] == "already_admitted"
    assert old.pin_release(store.dsn, APP)["status"] == "readmitted"
    await old.prepare()
    assert store.read("SELECT count(*) FROM batten_guard.installation_history") == [
        (2,)
    ]


def test_check_runs_every_step_and_changes_nothing(store: Store) -> None:
    store.provision("old")
    before = store.pin()
    found = store.release("new", entitlements=True).pin_release(
        store.dsn, APP, check=True
    )
    assert (found["status"], found["check"]) == ("readmitted", True)
    assert store.pin() == before and not store.batch()
    assert store.read(
        "SELECT to_regclass('batten_guard.installation_history') IS NULL"
    ) == [(True,)]


@pytest.mark.parametrize(
    ("options", "code"),
    [({"ddl": WIDER}, "tables_changed"), ({"multi": False}, "receipts_changed")],
)
def test_another_schema_is_refused_and_the_pin_stays(
    store: Store, options: dict[str, Any], code: str
) -> None:
    store.provision("old")
    before = store.pin()
    with pytest.raises(ValueError, match=f"^{code}: "):
        store.release("new", **options).pin_release(store.dsn, APP)
    assert store.pin() == before and store.kept()


def test_an_older_pin_never_takes_a_plan_on_trust(store: Store) -> None:
    """Also not from the pinned release itself: its plan may have been compiled again since."""
    old = store.provision("old")
    store.older_pin()
    for release in (old, store.release("new")):
        with pytest.raises(ValueError, match="^no_table_digest: "):
            release.pin_release(store.dsn, APP)
    given = Installed(digest("old"), tables_digest(DDL), DDL)
    found = old.pin_release(store.dsn, APP, installed=given)
    assert found["status"] == "already_admitted"
    assert store.pin() == (digest("old"), tables_digest(DDL))


def test_an_older_pin_is_adopted_with_the_installed_release_given(store: Store) -> None:
    store.provision("old")
    store.older_pin()
    given = Installed(digest("old"), tables_digest(DDL), DDL)
    other = Installed(digest("other"), tables_digest(DDL), DDL)
    with pytest.raises(ValueError, match="^installed_release_differs: "):
        store.release("new").pin_release(store.dsn, APP, installed=other)
    with pytest.raises(ValueError, match=r"^tables_changed: [\s\S]*\+ CREATE TABLE"):
        store.release("wide", ddl=WIDER).pin_release(store.dsn, APP, installed=given)
    found = store.release("new").pin_release(store.dsn, APP, installed=given)
    assert found["status"] == "readmitted"
    assert store.kept()


def test_rights_are_added_at_once_and_withdrawn_only_when_asked(store: Store) -> None:
    store.provision("old")
    with_rows = store.release("entitled", entitlements=True)
    assert with_rows.pin_release(store.dsn, APP)["left_over"] == []
    assert store.batch()
    without = store.release("without")
    with pytest.raises(ValueError, match="^not_admitted: "):
        without.pin_release(store.dsn, APP, withdraw=True)
    assert without.pin_release(store.dsn, APP)["left_over"] == ["entitlements"]
    assert store.batch()
    tried = without.pin_release(store.dsn, APP, withdraw=True, check=True)
    assert tried["withdrawn"] == ["entitlements"] and store.batch()
    done = without.pin_release(store.dsn, APP, withdraw=True)
    assert done["withdrawn"] == ["entitlements"] and not store.batch()
    assert without.pin_release(store.dsn, APP, withdraw=True)["withdrawn"] == []


async def test_a_release_that_starts_and_stops_emitting_and_its_record(
    store: Store,
) -> None:
    store.provision("old")
    emits = store.release("emits", emits=True)
    with pytest.raises(ValueError, match="^outbox_missing: "):
        emits.pin_release(store.dsn, APP)
    deployment: Any = SimpleNamespace(
        stores=StoresPlan("batten_store", ("audit", "messaging")),
        data=DataBinding(),
        artifact=SimpleNamespace(id="example.app"),
    )
    await provision_stores(deployment, HostedConnection(store.dsn), [APP])
    assert emits.pin_release(store.dsn, APP, audit=True)["left_over"] == []
    await emits.prepare()
    quiet = store.release("quiet", stores=True)
    assert quiet.pin_release(store.dsn, APP, audit=True)["left_over"] == ["outbox"]
    done = quiet.pin_release(store.dsn, APP, audit=True, withdraw=True)
    assert done["withdrawn"] == ["outbox"]
    with psycopg.connect(store.fake.admin, dbname=store.name) as db:
        assert db.execute(
            "SELECT has_table_privilege('batten_guard_runner',"
            " 'batten_store.messaging_messages', 'SELECT'),"
            " has_schema_privilege('batten_guard_runner', 'batten_store', 'USAGE')"
        ).fetchone() == (False, False)
    assert emits.pin_release(store.dsn, APP, audit=True)["status"] == "readmitted"
    await emits.prepare()
    rows = audit_rows(store)
    assert [(r[0], r[1], r[2]) for r in rows] == [
        ("release:readmitted", digest("old"), digest("emits")),
        ("release:readmitted", digest("emits"), digest("quiet")),
        ("release:rights_withdrawn", digest("quiet"), digest("quiet")),
        ("release:readmitted", digest("quiet"), digest("emits")),
    ]
    assert {r[3] for r in rows} == {f"database:{PROVISIONER}"}


def audit_rows(store: Store) -> list[tuple[Any, ...]]:
    with psycopg.connect(store.dsn) as db:
        owner = db.execute(
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace"
            " WHERE nspname = 'batten_store'"
        ).fetchone()
        assert owner is not None
        db.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(owner[0])))
        return db.execute(
            "SELECT operation, frame->'attributes'->>'previous',"
            " frame->'attributes'->>'release', actor"
            " FROM batten_store.audit_events ORDER BY seq"
        ).fetchall()


def test_no_audit_row_means_no_new_pin(store: Store) -> None:
    store.provision("old")
    before = store.pin()
    with pytest.raises(ValueError, match="^audit_unavailable: "):
        store.release("new", stores=True).pin_release(store.dsn, APP, audit=True)
    assert store.pin() == before


def test_it_waits_for_a_write_and_gives_up_as_busy(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.provision("old")
    before = store.pin()
    monkeypatch.setattr(_hosted_readmit, "LOCK_WAIT_MS", 200)
    with psycopg.connect(store.dsn) as writing:
        writing.execute("SELECT pg_advisory_lock(170086)")
        with pytest.raises(ValueError, match="^busy: "):
            store.release("new").pin_release(store.dsn, APP)
    assert store.pin() == before


def test_a_database_with_no_pin_is_refused(store: Store) -> None:
    with pytest.raises(ValueError, match="^not_provisioned: "):
        store.release("new").pin_release(store.dsn, APP)


__all__ = ["lakebase_fake"]
