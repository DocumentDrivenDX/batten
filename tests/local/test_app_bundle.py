from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / ".cache/approval-runtime/bin/batten"
MODEL = ROOT / "examples/time-tracker/time-tracker.umf.json"
KEY = "00000000000040008000000000000001"
INPUTS = json.dumps({
    "id": {"string": "entry-1"},
    "task": {"string": "Planning"},
    "minutes": {"integerToken": "30"},
})


def bundle(path: Path, *, digest_override: str | None = None) -> None:
    source = MODEL.read_bytes()
    manifest = json.dumps({
        "format": "batten.bundle/1",
        "application": {
            "id": "example.time-tracker",
            "sha256": digest_override or hashlib.sha256(source).hexdigest(),
            "path": "application.umf.json",
        },
    })
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", manifest)
        archive.writestr("application.umf.json", source)


def run(path: Path, data: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(CLI), "run", str(path), "--data", str(data), *args],
        capture_output=True,
        text=True,
        timeout=90,
    )


def outcome(process: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert process.returncode == 0, process.stdout + process.stderr
    return json.loads(process.stdout)


def test_time_tracker_uses_original_umf_commands_and_replays(tmp_path: Path) -> None:
    path = tmp_path / "time-tracker.bab"
    data = tmp_path / "data"
    bundle(path)

    uninitialized = run(path, data, "--operation", "list_time")
    assert uninitialized.returncode != 0
    assert "explicit local initialization required" in uninitialized.stderr
    assert not data.exists()

    args = ("--operation", "log_time", "--key", KEY, "--inputs", INPUTS)
    written = outcome(run(path, data, "--init", *args))
    assert written["status"] == "succeeded"
    assert written["result"] == {"status": "applied"}
    recovered = outcome(run(path, data, *args, "--phase", "observe"))
    assert recovered["status"] == "succeeded"
    assert recovered["invocation"] == written["invocation"] == KEY
    assert recovered["result"] == {"status": "recovered"}
    read = outcome(run(path, data, "--operation", "list_time"))
    assert read["status"] == "succeeded"
    assert read["result"]["rows"] == [
        {
            "id": "entry-1",
            "task": "Planning",
            "minutes": {"integerToken": "30"},
            "owner": "batten_bundle_local",
        }
    ]


def test_invalid_bundle_never_initializes_postgres(tmp_path: Path) -> None:
    path = tmp_path / "time-tracker.bab"
    data = tmp_path / "data"
    bundle(path, digest_override="0" * 64)
    bad = run(path, data, "--init", "--operation", "list_time")
    assert bad.returncode != 0
    assert "application digest differs" in bad.stderr
    assert not data.exists()


def test_archive_with_an_extra_entry_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "time-tracker.bab"
    data = tmp_path / "data"
    bundle(path)
    with ZipFile(path, "a") as archive:
        archive.writestr("../other.umf.json", "{}")
    bad = run(path, data, "--init", "--operation", "list_time")
    assert bad.returncode != 0
    assert "expected exactly manifest.json and application.umf.json" in bad.stderr
    assert not data.exists()
    assert not (tmp_path.parent / "other.umf.json").exists()


def test_a_bundle_that_holds_a_node_worker_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "old.bab"
    data = tmp_path / "data"
    with ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"format": "batten.bundle/2"}))
        archive.writestr("prepared.json", "{}")
        archive.writestr("worker.mjs", "")
    bad = run(path, data, "--init", "--operation", "list_time")
    assert bad.returncode != 0
    assert "holds a Node worker, which Batten no longer runs" in bad.stderr
    assert not data.exists()
