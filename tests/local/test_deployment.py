"""Verify document-driven Approval Desk startup through the installed CLI."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples/approval-desk"
RUNTIME = ROOT / ".cache/approval-runtime/bin/python"
MODEL = EXAMPLE / "model/approval.umf.json"
RESOURCE = "local:approval-desk"


def write_descriptor(root: Path, kind: str, **fields: Any) -> dict[str, str]:
    name = f"approval-desk.{kind}"
    key = f"batten.{kind}"
    raw = json.dumps({
        "umf": "0.10.0",
        "id": name,
        "vocabularies": {key: {"version": "0.1.0"}},
        "modules": [],
        "extensions": {key: {"kind": kind, "id": name, "version": "1", **fields}},
    }).encode()
    (root / f"{kind}.umf.json").write_bytes(raw)
    return {"id": name, "sha256": hashlib.sha256(raw).hexdigest()}


@pytest.fixture(scope="module")
def installed_profile() -> dict[str, Any]:
    command = (
        "import json; from approval_desk.deployment import local_module, local_cohort; "
        "print(json.dumps({'module': local_module(), 'cohort': local_cohort()}))"
    )
    result = subprocess.run(
        [str(RUNTIME), "-I", "-c", command],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def deployment(root: Path, installed: dict[str, Any]) -> dict[str, Any]:
    root.mkdir()
    release = {
        "id": "batten.approval-desk",
        "sha256": hashlib.sha256(MODEL.read_bytes()).hexdigest(),
    }
    app = write_descriptor(
        root,
        "application",
        sdk="batten/0.1",
        artifacts=[release],
        hooks=[],
        requires=[
            {
                "id": "data",
                "interface": {"id": "batten.data.relational", "version": "1"},
                "required": True,
            }
        ],
    )
    binding = {
        "consumer": app,
        "requirement": "data",
        "provider": "batten.local.postgres",
        "placement": "in-process",
        "ownership": "owned",
        "resource": RESOURCE,
        "settings": tomllib.loads((EXAMPLE / "local.toml").read_text()),
    }
    host = write_descriptor(
        root,
        "host",
        bindings=[binding],
        mode="local",
        identity="approval-desk.stub",
        modules=[installed["module"]],
        cohort=installed["cohort"],
        limits={"bytes": 1_048_576, "items": 1000, "depth": 32},
    )
    return {
        "application": {**app, "version": "1"},
        "host": {**host, "version": "1"},
        "release": release,
        "bindings": [binding],
        "access": {"use": ["user:alex@example.org"], "manage": []},
        "publish": {"publishers": [], "approvers": [], "approval": "none"},
        "data": {"resource": RESOURCE, "migration": "preserve"},
        "roles": [],
    }


def invoke(
    root: Path, data: Path, command: str, *args: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(RUNTIME),
            "-I",
            "-m",
            "approval_desk.cli",
            command,
            "--deployment",
            str(root),
            "--data",
            str(data),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_deployment_runs_approval_desk(
    tmp_path: Path, installed_profile: dict[str, Any]
) -> None:
    root, data = tmp_path / "documents", tmp_path / "data"
    env = deployment(root, installed_profile)
    write_descriptor(root, "environment", **env)
    initialized = invoke(root, data, "init")
    assert initialized.returncode == 0, initialized.stderr
    assert (data / "deployment.json").is_file()
    result = invoke(root, data, "call", "--actor", "alex", "--operation", "list")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "succeeded"
    env["access"]["use"] = []
    write_descriptor(root, "environment", **env)
    denied = invoke(root, data, "call", "--actor", "alex", "--operation", "list")
    assert denied.returncode != 0
    assert "actor has no environment access" in denied.stderr


INVALID_DEPLOYMENTS: list[tuple[Callable[[dict[str, Any]], None], str]] = [
    (
        lambda e: e["release"].update(sha256="0" * 64),
        "portable release pin differs",
    ),
    (lambda e: e["application"].update(sha256="0" * 64), "composition pin differs"),
    (lambda e: e["host"].update(sha256="0" * 64), "host pin differs"),
    (
        lambda e: e["bindings"][0].update(
            consumer={"id": "different", "sha256": "0" * 64}
        ),
        "binding consumer pin differs",
    ),
    (
        lambda e: e["bindings"][0].update(requirement="other"),
        "binding requirement is unknown",
    ),
    (
        lambda e: e["bindings"].append(e["bindings"][0]),
        "duplicate or unsupported bindings",
    ),
]


@pytest.mark.parametrize(("change", "message"), INVALID_DEPLOYMENTS)
def test_deployment_refuses_before_initialization(
    tmp_path: Path,
    installed_profile: dict[str, Any],
    change: Callable[[dict[str, Any]], None],
    message: str,
) -> None:
    root, data = tmp_path / "documents", tmp_path / "data"
    env = deployment(root, installed_profile)
    change(env)
    write_descriptor(root, "environment", **env)
    result = invoke(root, data, "init")
    assert result.returncode != 0
    assert message in result.stderr
    assert not data.exists()
