"""The local host with an operator's app engine: no worker in the bundle, no Node on the path."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import pytest
import test_store_readmit as worker_release
from batten.hosting.local._bundle import _archive_contents
from batten.umf_postgres.local.install_plan import write_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand

pytestmark = pytest.mark.integration

OPERATOR = """
from batten.hosting.local.engine import main
from batten.umf_postgres.local.app_engine import AppAnswer

class Engine:
    def __init__(self, definition):
        self.title = definition["title"]

    def answer(self, call):
        rows = call.records["sharing"]
        if call.operation == "snapshot":
            return AppAnswer({"ok": True, "title": self.title, "rows": rows})
        if call.operation == "add":
            made = {"id": call.inputs["id"], "version": 1}
            changed = {"version": rows[0]["version"] + 1}
            return AppAnswer({"ok": True}, [
                {"kind": "insert", "record": "sharing", "values": made},
                {"kind": "update", "record": "sharing", "key": rows[0]["id"], "values": changed},
            ])
        return AppAnswer({"ok": False, "code": "NOT_TODAY"})

main(Engine)
"""

PLAIN = "from batten.hosting.local._cli import main; main()"


def release(
    root: Path, name: str, fields: str = worker_release.FIELDS, *names: str
) -> tuple[list[str], list[str]]:
    """The re-admission suite's release, with its worker taken out."""
    run_args, admit = worker_release.release(
        root, name, fields, record_fields=("id", "version", *names)
    )
    path = Path(run_args[1])
    with ZipFile(path) as archive:
        files = {n: archive.read(n) for n in archive.namelist() if n != "worker.mjs"}
    value = {
        **json.loads(files["prepared.json"]),
        "format": "umf.app.local-postgres/2",
    }
    files["prepared.json"] = json.dumps(value).encode()
    manifest = json.loads(files["manifest.json"])
    manifest["prepared"] = {
        "prepared.json": worker_release.digest(files["prepared.json"])
    }
    files["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(path, "w") as archive:
        for member, body in files.items():
            archive.writestr(member, body)
    digest = worker_release.digest(files["manifest.json"])
    ddl = json.loads(Path(admit[3]).read_bytes())
    raw = write_install_plan(PreparedCommand(digest, value), tuple(ddl["statements"]))
    Path(admit[3]).write_bytes(raw)
    admit[1], admit[5] = digest, worker_release.digest(raw)
    return run_args, admit


def run(args: list[str], script: str = OPERATOR) -> subprocess.CompletedProcess[str]:
    source = os.pathsep.join(
        str(worker_release.ROOT / "packages" / p / "src")
        for p in ("batten-local", "batten", "batten-storage")
    )
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        env={
            "XDG_RUNTIME_DIR": worker_release.RUNTIME.name,
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": source,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


def outcome(done: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert done.stdout, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def add(base: list[str], key: str, given: str) -> list[str]:
    from datetime import UTC, datetime

    at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    args = [("add" if a == "snapshot" else a) for a in base]
    inputs = json.dumps({"id": given})
    return [*args, "--inputs", inputs, "--key", key, "--issued-at", at]


def test_an_engine_host_installs_acts_and_keeps_its_rows(tmp_path: Path) -> None:
    base, admit = release(tmp_path, "one")
    first = outcome(run([*base, "--init", *admit]))
    assert first["status"] == "succeeded"
    assert (first["result"]["title"], first["result"]["rows"]) == (
        "one",
        [worker_release.ROW],
    )
    done = outcome(run(add(base, "a" * 32, "added")))
    assert (done["status"], done["result"]["effects"]) == ("succeeded", 2)
    assert outcome(run(base))["result"]["rows"] == [
        {"id": "added", "version": 1},
        {"id": "example", "version": 8},
    ]


def test_a_changed_release_keeps_the_rows_when_it_is_readmitted(tmp_path: Path) -> None:
    base, admit = release(tmp_path, "one")
    assert outcome(run([*base, "--init", *admit]))["status"] == "succeeded"
    assert outcome(run(add(base, "a" * 32, "added")))["status"] == "succeeded"
    changed, again = release(
        tmp_path, "two", worker_release.FIELDS + ", memo text", "memo"
    )
    refused = run(changed)
    assert refused.returncode == 1 and "--readmit" in refused.stderr
    kept = outcome(run([*changed, "--readmit", *again]))["result"]
    assert kept["title"] == "two"
    assert kept["rows"] == [
        {"id": "added", "version": 1, "memo": None},
        {"id": "example", "version": 8, "memo": None},
    ]


def test_the_plain_command_does_not_run_a_bundle_that_needs_an_engine(
    tmp_path: Path,
) -> None:
    base, admit = release(tmp_path, "one")
    done = run([*base, "--init", *admit], PLAIN)
    assert done.returncode == 1
    assert "app engine (batten.hosting.local.engine)" in done.stderr
    assert not (tmp_path / "store").exists()


def test_an_engine_host_does_not_run_a_bundle_with_a_worker(tmp_path: Path) -> None:
    base, admit = worker_release.release(tmp_path, "one", worker_release.FIELDS)
    path = Path(base[1])
    with ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    files["worker.mjs"] = (
        b"console.log(JSON.stringify({outcome: {ok: true, rows: []}, effects: []}));\n"
    )
    manifest = json.loads(files["manifest.json"])
    manifest["prepared"] = {
        name: worker_release.digest(body)
        for name, body in files.items()
        if name not in {"manifest.json", "application.umf.json"}
    }
    files["manifest.json"] = json.dumps(manifest).encode()
    with ZipFile(path, "w") as archive:
        for member, body in files.items():
            archive.writestr(member, body)
    digest = worker_release.digest(files["manifest.json"])
    ddl = json.loads(Path(admit[3]).read_bytes())
    value = json.loads(files["prepared.json"])
    raw = write_install_plan(PreparedCommand(digest, value), tuple(ddl["statements"]))
    Path(admit[3]).write_bytes(raw)
    admit[1], admit[5] = digest, worker_release.digest(raw)
    done = run([*base, "--init", *admit])
    assert done.returncode == 1
    assert "takes a bundle without a worker" in done.stderr


def test_a_bundle_without_a_worker_carries_no_hook_code(tmp_path: Path) -> None:
    base, _ = release(tmp_path, "one")
    path = Path(base[1])
    with path.open("rb") as archive:
        assert "worker.mjs" not in _archive_contents(archive)
    with ZipFile(path, "a") as archive:
        archive.writestr("hooks/add.mjs", "")
    with path.open("rb") as archive, pytest.raises(ValueError, match="inventory"):
        _archive_contents(archive)
