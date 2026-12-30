"""The local host with an operator's app engine: the bundle carries no code."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import test_store_readmit as store_release
from test_store_readmit import release

pytestmark = pytest.mark.integration

PLAIN = "from batten.hosting.local._cli import main; main()"
FIELDS, ROW = store_release.FIELDS, store_release.ROW


def run(
    args: list[str], script: str = store_release.CLI
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        store_release.command(args, script),
        env=store_release.environment(),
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
    base, admit = release(tmp_path, "one", FIELDS)
    first = outcome(run([*base, "--init", *admit]))
    assert first["status"] == "succeeded"
    assert (first["result"]["title"], first["result"]["rows"]) == (
        "one",
        [ROW],
    )
    done = outcome(run(add(base, "a" * 32, "added")))
    assert (done["status"], done["result"]["effects"]) == ("succeeded", 1)
    assert outcome(run(base))["result"]["rows"] == [
        {"id": "added", "version": 1},
        {"id": "example", "version": 7},
    ]


def test_a_changed_release_keeps_the_rows_when_it_is_readmitted(tmp_path: Path) -> None:
    base, admit = release(tmp_path, "one", FIELDS)
    assert outcome(run([*base, "--init", *admit]))["status"] == "succeeded"
    assert outcome(run(add(base, "a" * 32, "added")))["status"] == "succeeded"
    changed, again = release(
        tmp_path, "two", FIELDS + ", memo text", record_fields=("id", "version", "memo")
    )
    refused = run(changed)
    assert refused.returncode == 1 and "--readmit" in refused.stderr
    kept = outcome(run([*changed, "--readmit", *again]))["result"]
    assert kept["title"] == "two"
    assert kept["rows"] == [
        {"id": "added", "version": 1, "memo": None},
        {"id": "example", "version": 7, "memo": None},
    ]


def test_the_plain_command_does_not_run_a_bundle_that_needs_an_engine(
    tmp_path: Path,
) -> None:
    base, admit = release(tmp_path, "one", FIELDS)
    done = run([*base, "--init", *admit], PLAIN)
    assert done.returncode == 1
    assert "app engine (batten.hosting.local.engine)" in done.stderr
    assert not (tmp_path / "store").exists()
