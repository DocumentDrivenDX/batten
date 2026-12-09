"""Provision and invoke a hosted release from installed, compiler-free wheels."""

import hashlib
import json
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from batten.hosting.databricks import _deployment
from prepare_databricks_app import prepare

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / ".cache/prepared-runtime/bin/python"
PHYSICAL = ROOT / "examples/time-tracker/time-tracker.umf.json"
WORKER = """import { readFileSync } from "node:fs";
const call = JSON.parse(readFileSync(0, "utf8"));
const effects = call.operation === "snapshot" ? [] : [{
  kind: "insert", record: "entries", values: {
    id: "new", owner: "batten_guard_runner", task: "written", minutes: 30
  }
}];
process.stdout.write(JSON.stringify({
  outcome: { ok: true, rows: call.records[0].rows }, effects
}));
"""

PROBE = """
import asyncio
import sys
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path

import psycopg
from batten.contracts import Actor, OperationCall
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._stage import stage
from batten.umf_postgres import hosted
from batten.umf_postgres.local import hosted_worker
from pgserver.postgres_server import get_server
from psycopg.conninfo import conninfo_to_dict, make_conninfo


# The fixture database is a local Unix socket; the TLS rule belongs to hosted databases.
hosted.require_tls_dsn = hosted_worker.require_tls_dsn = lambda dsn: dsn


import traceback
import batten.umf_postgres.local.app_worker as aw
_orig = aw.refused
def _refused(error, *a, **k):
    traceback.print_exception(error, file=sys.stderr)
    return _orig(error, *a, **k)
aw.refused = _refused


async def replay():
    absent = ("umf_core", "umf_access", "umf_codegen", "umf_weft", "weft")
    assert all(find_spec(name) is None for name in absent)
    directory = Path(sys.argv[1])
    deployment = load(directory, directory / "hosted.bab", sys.argv[2])
    data = directory / "pgdata"
    server = get_server(data, cleanup_mode="stop")
    try:
        admin = server.get_uri()
        assert conninfo_to_dict(admin)["host"].startswith("/")
        with psycopg.connect(admin) as connection:
            connection.execute("CREATE ROLE fixture_runtime LOGIN")
        runtime = make_conninfo(admin, user="fixture_runtime")
        with stage(deployment, runtime) as (provider, _):
            provider.provision(admin, "fixture_runtime", seed=True)
            await provider.prepare()
            actor = Actor(next(iter(deployment.identities)))
            read = OperationCall("snapshot", {}, actor)
            before = await provider.invoke(read)
            if before.status != "succeeded":
                import shutil, subprocess as sp
                node = shutil.which("node")
                print("DIAG", before, node, file=sys.stderr)
                child = sp.run([node, str(directory / "worker.mjs"), "x"], input=b'{"operation":"snapshot","records":[{"rows":[]}]}', capture_output=True, env={})
                print("DIAG child", child.returncode, child.stdout[:300], child.stderr[:800], file=sys.stderr)
            assert before.status == "succeeded"
            assert [row["id"] for row in before.result["rows"]] == ["seed"]
            call = OperationCall("submit", {}, actor, "a" * 32)
            assert (await provider.invoke(call)).result["status"] == "applied"
            assert (await provider.invoke(replace(call, phase="observe"))).result["status"] == "recovered"
            assert (await provider.invoke(call)).result["status"] == "recovered"
            after = await provider.invoke(read)
            assert [(r["id"], r["minutes"]) for r in after.result["rows"]] == [
                ("new", 30), ("seed", 10),
            ]
            denied = await provider.invoke(replace(read, actor=Actor("unbound")))
            assert denied.status == "denied"
            await provider.aclose()
        assert all(find_spec(name) is None for name in absent)
    finally:
        server.cleanup()
    assert not (data / "postmaster.pid").exists()


asyncio.run(replay())
"""


def _release(directory: Path) -> str:
    document = {
        "id": "fixture.hosted",
        "umf": "0.10.0",
        "modules": [{"extensions": {"umf.actions": {"actions": [{"id": "submit"}]}}}],
        "extensions": {"umf.app": {"roles": [{"id": "member"}]}},
    }
    source = json.dumps(document).encode()
    digest = hashlib.sha256(source).hexdigest()
    prepared = json.dumps({
        "format": "umf.app.local-postgres/1",
        "sourceSha256": digest,
        "operations": ["submit"],
        "actors": [{"id": "fixture", "name": "Fixture", "roles": ["member"]}],
        "physical": json.loads(PHYSICAL.read_bytes()),
        "records": [
            {"id": "entries", "key": "id", "fields": ["id", "owner", "task", "minutes"]}
        ],
        "seed": [
            {
                "record": {"element": "entries"},
                "rows": [
                    {
                        "id": "seed",
                        "owner": "batten_guard_runner",
                        "task": "seeded",
                        "minutes": 10,
                    },
                    {
                        "id": "private",
                        "owner": "fixture_other_owner",
                        "task": "not visible to the runtime role",
                        "minutes": 20,
                    },
                ],
            }
        ],
    }).encode()
    worker = WORKER.encode()
    members = {"prepared.json": prepared, "worker.mjs": worker}
    manifest = {
        "format": "batten.bundle/2",
        "application": {
            "id": document["id"],
            "sha256": digest,
            "path": "application.umf.json",
        },
        "prepared": {
            name: hashlib.sha256(body).hexdigest() for name, body in members.items()
        },
    }
    bundle = directory / "hosted.bab"
    with ZipFile(bundle, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("application.umf.json", source)
        for name, body in members.items():
            archive.writestr(name, body)
    (directory / "worker.mjs").write_bytes(worker)
    (directory / "app.js").write_text("// fixture")
    (directory / "app.css").write_text("/* fixture */")
    identities = directory / "identities.json"
    identities.write_text(
        json.dumps({
            "identityBindings": [
                {
                    "principal": "user:person@example.org",
                    "subject": "123@456",
                    "key": "fixture",
                }
            ],
            "roles": [{"role": "member", "principals": ["user:person@example.org"]}],
        })
    )
    return prepare(bundle, directory, identities, "postgres:fixture/compiled")


@pytest.mark.integration
def test_hosted_provision_and_recovery_use_only_the_approved_install_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    versions = subprocess.check_output(
        [
            str(RUNTIME),
            "-I",
            "-c",
            (
                "from importlib.metadata import distributions; import json; "
                "print(json.dumps({d.metadata['Name'].lower().replace('_', '-'): "
                "d.version for d in distributions()}))"
            ),
        ],
        text=True,
    )
    runtime_cohort = json.loads(versions)
    monkeypatch.setattr(_deployment, "version", runtime_cohort.__getitem__)
    approved = _release(tmp_path)
    result = subprocess.run(
        [str(RUNTIME), "-I", "-c", PROBE, str(tmp_path), approved],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.integration
def test_local_bundle_initializes_from_the_same_plan_in_compiler_free_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_deployment, "version", lambda name: "fixture-runtime")
    _release(tmp_path)
    bundle = tmp_path / "hosted.bab"
    with ZipFile(bundle) as archive:
        manifest = hashlib.sha256(archive.read("manifest.json")).hexdigest()
    plan = tmp_path / "postgres-install.json"
    digest = hashlib.sha256(plan.read_bytes()).hexdigest()
    data = tmp_path / "local-data"
    command = [
        str(RUNTIME),
        "-I",
        "-c",
        "from batten.hosting.local._cli import main; main()",
        "run",
        str(bundle),
        "--data",
        str(data),
        "--init",
        "--prepared-sha256",
        manifest,
        "--postgres-install",
        str(plan),
        "--actor",
        "fixture",
        "--operation",
        "snapshot",
    ]
    bad = subprocess.run(
        [*command, "--postgres-install-sha256", "0" * 64],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert bad.returncode != 0
    assert "trusted PostgreSQL install plan digest differs" in bad.stderr
    assert not data.exists()
    result = subprocess.run(
        [*command, "--postgres-install-sha256", digest],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = json.loads(result.stdout)["result"]["rows"]
    assert [(row["id"], row["minutes"]) for row in rows] == [("seed", 10)]
    assert not (data / "pgdata/postmaster.pid").exists()
