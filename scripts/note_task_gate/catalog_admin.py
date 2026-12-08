"""Replay the exact pinned PostgreSQL migration artifacts with the admin-only wheel."""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.metadata
import importlib.util
import json
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg import sql

if TYPE_CHECKING:
    from collections.abc import Callable

    apply_prepared_table_migration: Callable[..., dict[str, Any]]
    inspect_prepared_table_history: Callable[..., dict[str, Any]]
else:
    from umf_migration_runtime import (
        apply_prepared_table_migration,
        inspect_prepared_table_history,
    )

ROOT = Path(__file__).resolve().parent
ACTORS = ("batten8_actor", "batten8_other")
INITIAL = "dfbd9b47cfe4c5e4826d39f7f95f270115e5594f051b5804ccca3d511b620718"
FORWARD = "d8889dba1b3a71c0a8b22fe1baaa59adbb591edb024e1e9649e94db1274e3973"
INITIAL_PLAN = "b9277952cccb3f4f6ede058f5bd858e5ce944902b09dcd35c6eae0c9ff88f730"
FORWARD_PLAN = "9b710840ce13e0e5ac7b207f2a152d9e59421e795818de96818d72f1bb5c55b5"


def verify_install() -> dict[str, object]:
    prefix = Path(sys.prefix).resolve()
    forbidden = ("umf", "umf_access", "umf_codegen", "umf_weft", "weft", "lintel")
    assert all(importlib.util.find_spec(name) is None for name in forbidden)
    installed: dict[str, str] = {}
    files = 0
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"]
        installed[name.lower().replace("_", "-")] = dist.version
        for entry in dist.files or ():
            if entry.hash is None:
                continue
            path = Path(str(entry.locate())).resolve()
            assert prefix in path.parents and entry.hash.mode == "sha256"
            digest = base64.urlsafe_b64encode(
                hashlib.sha256(path.read_bytes()).digest()
            )
            assert digest.decode().rstrip("=") == entry.hash.value, name
            files += 1
    expected = {"umf-migration-runtime", "psycopg", "psycopg-binary"}
    if sys.version_info < (3, 13):
        expected.add("typing-extensions")
    embedded = {"pgserver-pg18", "fasteners", "platformdirs", "psutil"}
    assert installed.keys() in (expected, expected | embedded)
    for name in ("umf_migration_runtime", "psycopg", "psycopg_binary"):
        spec = importlib.util.find_spec(name)
        assert spec and spec.origin and prefix in Path(spec.origin).resolve().parents
    return {
        "distributions": installed,
        "filesVerified": files,
        "compilerModulesAbsent": True,
        "allRuntimeImportsFromWheelInstall": True,
    }


@contextmanager
def owner(connection):
    with connection.transaction():
        connection.execute("SET LOCAL ROLE batten8_owner")
        connection.execute("SET LOCAL search_path=pg_catalog")
        yield


def apply(connection, file: str, artifact: str, plan: str, head: str | None, **replay):
    with owner(connection):
        return apply_prepared_table_migration(
            connection,
            (ROOT / file).read_bytes(),
            trusted_artifact_digest=artifact,
            approved_digest=plan,
            expected_head=head,
            person_roles=ACTORS,
            **replay,
        )


def install(dsn: str, data: Path) -> dict[str, object]:
    with psycopg.connect(dsn, autocommit=True) as connection:
        version = connection.execute("SHOW server_version").fetchone()
        assert version is not None and version[0].startswith("18.")
        for role in ("batten8_owner", "batten8_person", "batten8_batch", *ACTORS):
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"
                ).format(sql.Identifier(role))
            )
        for actor in ACTORS:
            connection.execute(
                sql.SQL(
                    "GRANT batten8_person TO {} WITH INHERIT TRUE, SET FALSE"
                ).format(sql.Identifier(actor))
            )
        connection.execute("CREATE SCHEMA batten8_demo AUTHORIZATION batten8_owner")
        entry = apply(
            connection, "fixture-deployment.json", INITIAL, INITIAL_PLAN, None
        )
        seed(connection)
    reference = entry["installationReference"]
    (data / "installation-reference.json").write_text(json.dumps(reference))
    (data / "migration.json").write_text(
        json.dumps({"headDigest": entry["headDigest"]})
    )
    return {"databaseVersion": version[0], "headDigest": entry["headDigest"]}


def seed(connection) -> None:
    for key, note_owner, enabled, amount in (
        ("a", ACTORS[0], False, "123456.78"),
        ("b", ACTORS[0], True, "0.01"),
        ("c", ACTORS[1], False, "-123456.78"),
        ("d", ACTORS[1], True, "1.23"),
        ("e", ACTORS[0], True, "0.01"),
        ("f", ACTORS[0], False, "-123456.78"),
    ):
        connection.execute(
            "INSERT INTO batten8_demo.notes (id,owner,enabled,amount,payload) VALUES (%s,%s,%s,%s,%s)",
            (key, note_owner, enabled, amount, "target-value-" + key),
        )
        connection.execute(
            "INSERT INTO batten8_demo.tasks (task_id,task_owner,task_value) VALUES (%s,%s,%s)",
            (key, ACTORS[int(key in ("b", "d"))], "root-value-" + key),
        )


def snapshot(connection):
    return (
        connection.execute("SELECT * FROM batten8_demo.notes ORDER BY id").fetchall(),
        connection.execute(
            "SELECT * FROM batten8_demo.tasks ORDER BY task_id"
        ).fetchall(),
    )


class InjectedRollback(Exception):
    """Abort after DDL and the pending ledger entry, before commit."""


def forward(dsn: str, data: Path) -> dict[str, object]:
    head = json.loads((data / "migration.json").read_bytes())["headDigest"]
    with psycopg.connect(dsn, autocommit=True) as connection:
        baseline = snapshot(connection)
        try:
            with connection.transaction():
                pending = apply(connection, "forward.json", FORWARD, FORWARD_PLAN, head)
                assert pending["generation"] == 2
                raise InjectedRollback
        except InjectedRollback:
            pass
        assert connection.execute(
            "SELECT to_regclass('batten8_demo.notes_owner_lookup') IS NULL"
        ).fetchone() == (True,)
        assert snapshot(connection) == baseline
        applied = apply(connection, "forward.json", FORWARD, FORWARD_PLAN, head)
        assert snapshot(connection) == baseline
    committed = applied["headDigest"]
    with psycopg.connect(dsn, autocommit=True) as fresh:
        with owner(fresh):
            inspection = inspect_prepared_table_history(
                fresh,
                (ROOT / "forward.json").read_bytes(),
                trusted_artifact_digest=FORWARD,
                expected_head=committed,
                person_roles=ACTORS,
            )
        replay = apply(
            fresh,
            "forward.json",
            FORWARD,
            FORWARD_PLAN,
            head,
            expected_replay_head=committed,
        )
        assert replay["status"] == "already-applied"
    return {
        "status": "pass",
        "compilerModulesAbsent": True,
        "artifactSha256": FORWARD,
        "planDigest": FORWARD_PLAN,
        "predecessorHead": head,
        "head": committed,
        "preservedNotes": len(baseline[0]),
        "preservedTasks": len(baseline[1]),
        "inspection": inspection,
        "rollbackVerified": True,
        "recoveryVerified": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("verify", "install", "forward"))
    parser.add_argument("--dsn")
    parser.add_argument("--data", type=Path)
    args = parser.parse_args()
    checked = verify_install()
    if args.operation == "verify":
        result = checked
    else:
        if not args.dsn or args.data is None:
            parser.error(
                "install and forward require a database and fixture data directory"
            )
        run = install if args.operation == "install" else forward
        result = run(args.dsn, args.data)
    print(json.dumps(result, default=str))


if __name__ == "__main__":
    main()
