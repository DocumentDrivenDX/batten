"""Exercise re-admission through the bundled CLI and its real local PostgreSQL store."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from zipfile import ZipFile

import pytest
from batten.umf_postgres.local.install_plan import write_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand
from pgserver.postgres_server import POSTGRES_BIN_PATH

NODE = shutil.which("node")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(NODE is None, reason="requires Node for the local worker"),
]

# pgserver starts and stops all of a user's clusters under one lock in the runtime directory. With
# their own, these commands do not wait for other test runs. In `/tmp`: socket paths are short.
RUNTIME = tempfile.TemporaryDirectory(prefix="batten-", dir="/tmp")
CLI = "from batten.hosting.local._cli import main; main()"
ROOT = Path(__file__).resolve().parents[2]
FIELDS = "id text PRIMARY KEY, version integer NOT NULL"
ROW: dict[str, object] = {"id": "example", "version": 7}
WORKER = """
import { readFileSync } from 'node:fs';
const {operation, records, inputs} = JSON.parse(readFileSync(0, 'utf8'));
const rows = records[0].rows;
const effects = {
  remove: [{kind: 'delete', record: 'sharing', key: inputs.id ?? 'example'}],
  add: [{kind: 'insert', record: 'sharing', values: {id: 'added', version: 1, ...(inputs.memoSize ? {memo: 'x'.repeat(inputs.memoSize)} : {})}}],
  change: rows[0].version === inputs.expected
    ? [{kind: 'update', record: 'sharing', key: 'example', values: {version: inputs.expected + 1}}]
    : [],
}[operation] ?? [];
console.log(JSON.stringify({outcome: {ok: true, rows: operation === "snapshot" ? rows : []}, effects}));
"""


def release(
    root: Path,
    name: str,
    fields: str,
    *extra: str,
    record_fields: tuple[str, ...] = ("id", "version"),
    rows: Sequence[Mapping[str, object]] | None = None,
) -> tuple[list[str], list[str]]:
    document = json.dumps({
        "id": "example.sharing",
        "umf": "0.10.0",
        "title": name,
        "modules": [
            {
                "extensions": {
                    "umf.actions": {
                        "actions": [
                            {
                                "id": op,
                                "authorization": {
                                    "kind": "policy",
                                    "profile": "p",
                                    "resources": [],
                                },
                            }
                            for op in ("remove", "add", "change")
                        ]
                    }
                }
            }
        ],
    }).encode()
    value = {
        "format": "umf.app.local-postgres/1",
        "sourceSha256": digest(document),
        "actors": [{"id": "alex", "name": "Alex", "roles": []}],
        "operations": ["remove", "add", "change"],
        "records": [{"id": "sharing", "key": "id", "fields": record_fields}],
        "seed": [
            {"record": {"element": "sharing"}, "rows": [ROW] if rows is None else rows}
        ],
    }
    members = {
        "prepared.json": json.dumps(value).encode(),
        "worker.mjs": WORKER.encode(),
    }
    manifest = json.dumps({
        "format": "batten.bundle/2",
        "application": {
            "id": "example.sharing",
            "sha256": digest(document),
            "path": "application.umf.json",
        },
        "prepared": {path: digest(body) for path, body in members.items()},
    }).encode()
    archive = root / f"{name}.bab"
    with ZipFile(archive, "w") as bundle:
        for path, body in {
            "manifest.json": manifest,
            "application.umf.json": document,
            **members,
        }.items():
            bundle.writestr(path, body)
    ddl = (
        f"CREATE TABLE app_data.sharing ({fields})",
        "GRANT USAGE ON SCHEMA app_data TO batten_guard_runner",
        "GRANT SELECT ON app_data.sharing TO batten_guard_runner",
        *extra,
    )
    plan = root / f"{name}.json"
    raw = write_install_plan(PreparedCommand(digest(manifest), value), ddl)
    plan.write_bytes(raw)
    return (
        [
            "run",
            str(archive),
            "--data",
            str(root / "store"),
            "--operation",
            "snapshot",
            "--actor",
            "alex",
        ],
        [
            "--prepared-sha256",
            digest(manifest),
            "--postgres-install",
            str(plan),
            "--postgres-install-sha256",
            digest(raw),
        ],
    )


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def command(args: list[str], script: str = CLI) -> list[str]:
    return [sys.executable, "-c", script, *args]


def environment() -> dict[str, str]:
    assert NODE is not None
    return {
        "XDG_RUNTIME_DIR": RUNTIME.name,
        "PATH": os.pathsep.join((str(Path(NODE).parent), os.defpath)),
        "PYTHONPATH": os.pathsep.join(
            str(ROOT / path)
            for path in (
                "packages/batten-local/src",
                "packages/batten/src",
                "packages/batten-storage/src",
            )
        ),
    }


def run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command(args), env=environment(), capture_output=True, text=True, timeout=30
    )


def snapshot(args: list[str]) -> list[dict[str, object]]:
    result = run(args)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.splitlines()[-1])["result"]["rows"]


@pytest.fixture
def old(tmp_path: Path) -> list[str]:
    args, pins = release(tmp_path, "old", FIELDS)
    assert snapshot([*args, "--init", *pins]) == [ROW]
    return args


def test_optional_field_keeps_sharing_identity_and_version(
    tmp_path: Path,
    old: list[str],
) -> None:
    new, pins = release(
        tmp_path,
        "new",
        FIELDS + ", note text",
        "GRANT UPDATE (note) ON app_data.sharing TO batten_guard_runner",
        record_fields=("id", "version", "note"),
    )
    refused = run([*new, "--readmit", *pins[:-1], "0" * 64])
    assert "trusted PostgreSQL install plan digest differs" in refused.stderr
    refused = run([*new, "--readmit", pins[0], "0" * 64, *pins[2:]])
    assert "supply its manifest digest" in refused.stderr
    assert snapshot(old) == [ROW]
    migrated = run([*new, "--readmit", *pins])
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert 'ALTER TABLE "app_data"."sharing" ADD COLUMN "note"' in migrated.stdout
    assert "GRANT UPDATE" in migrated.stdout
    assert snapshot(new) == [{**ROW, "note": None}]
    assert "installed release digest differs" in run(old).stderr
    _, old_pins = release(tmp_path, "old", FIELDS)
    downgrade = run([*old, "--readmit", *old_pins])
    assert downgrade.returncode == 1
    assert "sharing.note: field was removed or renamed" in downgrade.stderr
    assert snapshot(new) == [{**ROW, "note": None}]
    pending = operation(new, "change", '{"expected":7}')
    assert run(pending).returncode == 0
    assert snapshot(new) == [{**ROW, "version": 8, "note": None}]


def test_default_and_unchanged_tables(tmp_path: Path, old: list[str]) -> None:
    fields = (
        FIELDS
        + """, visibility text COLLATE "C" DEFAULT ('private'::text COLLATE "C") NOT NULL"""
    )
    new, pins = release(tmp_path, "default", fields)
    expected = [{**ROW, "visibility": "private"}]
    admitted = run([*new, "--readmit", *pins])
    assert admitted.returncode == 0, admitted.stderr
    assert (
        """DEFAULT ('private'::text COLLATE "C")""" in admitted.stdout.splitlines()[0]
    )
    assert snapshot(new) == expected
    same, pins = release(tmp_path, "same", fields)
    assert snapshot([*same, "--readmit", *pins]) == expected


@pytest.mark.parametrize(
    ("fields", "diagnostic"),
    [
        ("id text PRIMARY KEY", "sharing.version: field was removed or renamed"),
        (
            "id text PRIMARY KEY, revision integer NOT NULL",
            "sharing.version: field was removed or renamed",
        ),
        ("id text PRIMARY KEY, version text NOT NULL", "sharing.version: field type"),
        (
            FIELDS + ", note text NOT NULL",
            "sharing.note: new required field has no default",
        ),
        (
            FIELDS + ", CHECK (version > 7)",
            "sharing.version: key or constraint changed",
        ),
        (
            "id text NOT NULL, version integer NOT NULL PRIMARY KEY",
            "sharing.id: key or constraint changed",
        ),
        (
            FIELDS + ", rank integer DEFAULT 0 NOT NULL CHECK (rank > 0)",
            "sharing.rank: key or constraint changed",
        ),
    ],
)
def test_refused_changes_leave_the_old_build_usable(
    tmp_path: Path,
    old: list[str],
    fields: str,
    diagnostic: str,
) -> None:
    new, pins = release(tmp_path, "refused", fields)
    result = run([*new, "--readmit", *pins])
    assert result.returncode == 1, result.stdout + result.stderr
    assert diagnostic in result.stderr
    assert snapshot(old) == [ROW]


KILL_SCRIPT = """
import time
from pathlib import Path
from batten.umf_postgres.local import app_worker

def pause():
    print("kill here", flush=True)
    time.sleep(60)

if sys.argv.pop(1) == "before":
    replace = Path.replace
    def interrupted(self, target):
        result = replace(self, target)
        if self.name == "prepared.sha256.new":
            pause()
        return result
    Path.replace = interrupted
else:
    readmit = app_worker.AppWorkerPostgres._readmit
    def interrupted(self, ddl):
        readmit(self, ddl)
        pause()
    app_worker.AppWorkerPostgres._readmit = interrupted
"""


@pytest.fixture
def crash_store(tmp_path: Path, old: list[str]) -> Iterator[tuple[Path, list[str]]]:
    yield tmp_path, old
    # SIGKILL leaves a stale client PID in pgserver's handle registry. Stop this
    # fixture's server explicitly if the recovery client did not stop it.
    pgdata = tmp_path / "store" / "pgdata"
    if (pgdata / "postmaster.pid").exists():
        subprocess.run(
            [str(POSTGRES_BIN_PATH / "pg_ctl"), "-w", "stop", "-D", str(pgdata)],
            check=True,
            timeout=30,
            capture_output=True,
        )


@pytest.mark.parametrize("when", ["before", "after"])
def test_killed_process_leaves_one_complete_release(
    crash_store: tuple[Path, list[str]], when: str
) -> None:
    tmp_path, old = crash_store
    new, pins = release(tmp_path, "new", FIELDS + ", note text")
    child = subprocess.Popen(
        command([when, *new, "--readmit", *pins], "import sys\n" + KILL_SCRIPT + CLI),
        env=environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert child.stdout is not None
    try:
        assert child.stdout.readline().startswith("Readmit ")
        assert child.stdout.readline().strip() == "kill here"
    finally:
        child.kill()
        child.communicate(timeout=30)
    if when == "before":
        assert snapshot(old) == [ROW]
        assert "installed release digest differs" in run(new).stderr
        assert snapshot([*new, "--readmit", *pins]) == [{**ROW, "note": None}]
    else:
        assert snapshot(new) == [{**ROW, "note": None}]
        assert "installed release digest differs" in run(old).stderr


def operation(args: list[str], name: str, inputs: str = "{}") -> list[str]:
    call = [*args]
    call[call.index("snapshot")] = name
    return [*call, "--key", "a" * 32, "--inputs", inputs]


def test_write_keeps_a_full_table_readable(tmp_path: Path) -> None:
    args, pins = release(
        tmp_path,
        "full",
        FIELDS,
        rows=[ROW, *({"id": str(i), "version": 1} for i in range(999))],
    )
    assert len(snapshot([*args, "--init", *pins])) == 1000
    rejected = run(operation(args, "add"))
    assert rejected.returncode == 1
    assert json.loads(rejected.stdout)["code"] == "STORE_LIMIT_EXCEEDED"
    assert len(snapshot(args)) == 1000
    delete = operation(args, "remove")
    delete[delete.index("--key") + 1] = "b" * 32
    assert run(delete).returncode == 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE batten_previous_data.sharing SET version = 999",
        "DELETE FROM batten_previous_data.sharing",
        "DELETE FROM batten_guard.receipts",
        "GRANT ALL ON batten_guard.receipts TO PUBLIC",
        "COMMIT; SELECT 1/0",
        "CREATE TABLE app_data.extra (id text); SELECT 1",
        "CREATE TABLE app_data.stashed AS SELECT * FROM batten_previous_data.sharing",
        "CREATE TABLE app_data.stashed (id) AS SELECT (1) WHERE FALSE",
        "COMMENT ON FUNCTION pg_catalog.now() IS 'clock'",
        "COMMENT ON SCHEMA app_data IS 'data'",
        "COMMENT ON TABLE batten_guard.receipts IS 'receipts'",
        "COMMENT ON TABLE batten_previous_data.sharing IS 'previous'",
        "COMMENT ON COLUMN batten_previous_data.sharing.id IS 'previous'",
        "COMMENT ON TABLE app_data.sharing IS 'a'; SELECT 1",
        "COMMENT ON TABLE app_data.sharing IS 'a' || current_user",
        "COMMENT ON TABLE app_data.sharing IS E'a\\'; SELECT 1",
    ],
)
def test_readmission_refuses_statements_outside_install_ddl(
    tmp_path: Path, old: list[str], statement: str
) -> None:
    new, pins = release(tmp_path, "new", FIELDS + ", note text", statement)
    result = run([*new, "--readmit", *pins])
    assert result.returncode == 1 and "install statement" in result.stderr
    assert snapshot(old) == [ROW]


def test_readmission_accepts_table_and_field_descriptions(
    tmp_path: Path, old: list[str]
) -> None:
    # The install compiler describes records and fields with COMMENT ON.
    new, pins = release(
        tmp_path,
        "described",
        FIELDS + ", note text",
        """COMMENT ON TABLE "app_data"."sharing" IS E'Who it''s shared with\\nand why'""",
        """COMMENT ON COLUMN "app_data"."sharing"."note" IS E'user:<email> or \\\\'""",
        "COMMENT ON COLUMN app_data.sharing.id IS 'plain ''text'''",
        "COMMENT ON COLUMN app_data.sharing.version IS NULL",
        record_fields=("id", "version", "note"),
    )
    admitted = run([*new, "--readmit", *pins])
    assert admitted.returncode == 0, admitted.stdout + admitted.stderr
    assert 'ALTER TABLE "app_data"."sharing" ADD COLUMN "note"' in admitted.stdout
    assert snapshot(new) == [{**ROW, "note": None}]
    same, pins = release(
        tmp_path,
        "redescribed",
        FIELDS + ", note text",
        "COMMENT ON TABLE app_data.sharing IS 'Shared rows'",
        record_fields=("id", "version", "note"),
    )
    assert snapshot([*same, "--readmit", *pins]) == [{**ROW, "note": None}]


def test_legacy_readmission_cannot_reuse_the_old_tables_pin(
    tmp_path: Path, old: list[str]
) -> None:
    _, old_pins = release(tmp_path, "old", FIELDS)
    new, pins = release(tmp_path, "new", FIELDS + ", note text")
    assert snapshot([*new, "--readmit", *pins]) == [{**ROW, "note": None}]
    legacy_table_pin = (tmp_path / "store" / "tables.sha256").read_text()
    old_statements = json.loads(Path(old_pins[3]).read_text())["statements"]
    assert legacy_table_pin != digest(json.dumps(old_statements).encode())
    assert not re.fullmatch("[0-9a-f]{64}", legacy_table_pin)
    assert run(old).returncode == 1


def test_readmission_refuses_an_open_legacy_host(
    tmp_path: Path, old: list[str]
) -> None:
    new, pins = release(tmp_path, "new", FIELDS + ", note text")
    script = """
import sys
from pathlib import Path
from pgserver import get_server
with get_server(Path(sys.argv[1]) / "pgdata") as server:
    print("legacy server open", flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        command([str(tmp_path / "store")], script),
        env=environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout is not None
        try:
            assert child.stdout.readline().strip() == "legacy server open"
            result = run([*new, "--readmit", *pins])
            assert result.returncode == 1 and "store is in use" in result.stderr
        finally:
            child.communicate(timeout=30)
    assert snapshot(old) == [ROW]


def _large_store(tmp_path: Path) -> tuple[list[str], str]:
    fields = FIELDS + ", memo text NOT NULL"
    rows = [{"id": f"{i:04}", "version": 7, "memo": "x" * 4100} for i in range(990)]
    args, pins = release(
        tmp_path, "large", fields, rows=rows, record_fields=("id", "version", "memo")
    )
    assert len(snapshot([*args, "--init", *pins])) == 990
    return args, fields


def test_write_keeps_snapshot_below_byte_limit(tmp_path: Path) -> None:
    args, _ = _large_store(tmp_path)
    rejected = run(operation(args, "add", '{"memoSize":110000}'))
    assert rejected.returncode == 1
    assert json.loads(rejected.stdout)["code"] == "STORE_LIMIT_EXCEEDED"
    assert len(snapshot(args)) == 990


def test_readmission_keeps_snapshot_below_byte_limit(tmp_path: Path) -> None:
    args, fields = _large_store(tmp_path)
    new, pins = release(
        tmp_path,
        "larger",
        fields + f", note text DEFAULT '{'x' * 80}' NOT NULL",
    )
    refused = run([*new, "--readmit", *pins])
    assert refused.returncode == 1 and "worker inputs exceed limit" in refused.stderr
    assert len(snapshot(args)) == 990


def test_write_reserves_room_for_delete_inputs(tmp_path: Path) -> None:
    args, _ = _large_store(tmp_path)
    added = run(operation(args, "add", '{"memoSize":45000}'))
    assert added.returncode == 1
    assert json.loads(added.stdout)["code"] == "STORE_LIMIT_EXCEEDED"
    delete = operation(
        args, "remove", json.dumps({"id": "0000", "reason": "x" * 60000})
    )
    delete[delete.index("--key") + 1] = "b" * 32
    assert run(delete).returncode == 0
    assert len(snapshot(args)) == 989


def test_readmission_refuses_new_tables(tmp_path: Path, old: list[str]) -> None:
    new, pins = release(
        tmp_path, "new", FIELDS, "CREATE TABLE app_data.team (id text PRIMARY KEY)"
    )
    refused = run([*new, "--readmit", *pins])
    assert refused.returncode == 1
    assert (
        "cannot readmit team: new tables are not supported by readmission"
        in refused.stderr
    )
    assert snapshot(old) == [ROW]
