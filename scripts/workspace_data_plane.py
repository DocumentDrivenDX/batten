"""Operator-run probes of the Databricks data-plane adapters on the dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only `batten-test-*` resources with a random
suffix (a scratch schema with a volume and a table, a secret scope, a Lakebase project, an app
for its service principal, jobs, and the bundle the platform probe deploys), runs
`probes/data_plane.py` and `probes/volumes_smoke.py` from this machine and
`probes/lakebase_entry.py` in a serverless job (Lakebase is private-linked), then lists and
deletes everything it made, including after a failure. Nothing it produces is committed.

    export PYTHONPATH=packages/batten-storage/src:packages/batten/src:packages/batten-local/src
    uv run python scripts/workspace_data_plane.py --plan
    uv run python scripts/workspace_data_plane.py --run

Covered: the Unity Catalog Volumes adapter on Files API 2.0, the secrets source, the Databricks
SQL executor, the Jobs backend, the platform bundle provider with the real CLI deploy, and the
`batten.lakebase` credential. Not covered: the `batten-databricks platform` command itself
(its ledger is PostgreSQL, which this machine cannot reach), a job run as a service principal."""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from databricks.sdk import WorkspaceClient
from probes.data_plane import (
    files_probe,
    jobs_probe,
    run_as_probe,
    secrets_probe,
    slow_sql_probe,
    sql_probe,
)
from probes.platform_probe import build_world, platform_probe
from workspace_stores import (
    CATALOG,
    PREFIX,
    ROOT,
    check_name,
    check_profile,
    databricks,
    user_name,
)

PROFILE = "ashlar-dev"
WAREHOUSE = "dev-default-serverless"
PROBES = ROOT / "scripts/probes"
LAKEBASE_CHECKS = (
    "verify-full connect",
    "TLS 1.2 or later",
    "one mint serves five connections",
    "invalidate re-mints",
    "rejection messages",
    "rejected password: invalidate and retry once",
    "expire_time within",
    "40 sequential mints",
)
failures: list[str] = []


class Names:
    def __init__(self, token: str) -> None:
        self.token = token
        self.schema = f"batten_test_data_{token}"
        self.assets = f"batten_test_assets_{token}"
        self.volume = f"{PREFIX}vol-{token}"
        self.scope = f"{PREFIX}secrets-{token}"
        self.project = f"{PREFIX}data-{token}"
        self.app = f"{PREFIX}data-{token}"
        self.jobs = f"{PREFIX}jobs-{token}"
        self.table = f"{CATALOG}.{self.schema}.items"
        self.volume_root = f"/Volumes/{CATALOG}/{self.schema}/{self.volume}"
        self.endpoint = f"projects/{self.project}/branches/production/endpoints/primary"

    def folders(self, user: str) -> list[str]:
        base = f"/Workspace/Users/{user}"
        return [
            f"{base}/{PREFIX}data-{self.token}",
            f"{base}/{PREFIX}assets-{self.token}",
            f"{base}/.bundle/{PREFIX}assets-{self.token}",
        ]


def report(name: str, ok: bool, seen: object = "") -> None:
    if not ok:
        failures.append(name)
    print(f"{'ok  ' if ok else 'FAIL'} {name} {seen}", flush=True)


def plan(names: Names) -> list[str]:
    return [
        f"schema          {CATALOG}.{names.schema}  with volume {names.volume} and table items",
        f"secret scope    {names.scope}  (a fabricated value, written and deleted)",
        f"Lakebase        {names.project}  (Autoscaling, 60 s suspend)",
        f"app             {names.app}  (no compute; only its service principal is used)",
        f"jobs            {names.jobs}.*  (serverless; one */5 schedule, one 5-minute sleep it cancels)",
        f"platform bundle schema {CATALOG}.{names.assets} with a volume and a job, deployed by the CLI",
        "then: Files API 2.0 smoke, secrets, SQL, jobs, platform, and a serverless Lakebase job; delete all",
    ]


def create(profile: str, names: Names, user: str) -> None:
    databricks(profile, "schemas", "create", names.schema, CATALOG)
    databricks(
        profile, "volumes", "create", CATALOG, names.schema, names.volume, "MANAGED"
    )
    databricks(profile, "secrets", "create-scope", check_name(names.scope))
    body = {
        "spec": {
            "display_name": check_name(names.project),
            "pg_version": 18,
            "default_endpoint_settings": {"suspend_timeout_duration": "60s"},
        }
    }
    databricks(
        profile, "postgres", "create-project", names.project, "--json", json.dumps(body)
    )
    databricks(
        profile,
        "apps",
        "create",
        "--no-compute",
        "--no-wait",
        "--json",
        json.dumps({"name": check_name(names.app)}),
    )
    entry = names.folders(user)[0]
    databricks(profile, "workspace", "mkdirs", entry)
    for name, text in (
        ("entry.py", "import sys\nprint('batten-test-entry', sys.argv[1:])\n"),
        ("sleep.py", "import time\ntime.sleep(300)\n"),
    ):
        with tempfile.TemporaryDirectory(prefix="batten-entry-") as folder:
            local = Path(folder) / name
            local.write_text(text)
            databricks(
                profile,
                "workspace",
                "import",
                f"{entry}/{name}",
                "--file",
                str(local),
                "--format",
                "RAW",
                "--language",
                "PYTHON",
                "--overwrite",
            )


def volumes(profile: str, names: Names, host: str) -> None:
    """The Volumes adapter on Files API 2.0 at two write caps, and 3.0 for the record."""
    with tempfile.TemporaryDirectory(prefix="batten-token-") as folder:
        token = Path(folder) / "token"
        out = json.loads(databricks(profile, "auth", "token", check=True))
        token.write_text(out["access_token"])
        token.chmod(0o600)
        for api, cap in (("2.0", "5"), ("2.0", "64"), ("3.0", "5")):
            command = [
                sys.executable,
                str(PROBES / "volumes_smoke.py"),
                "--api",
                api,
                "--part-mb",
                cap,
                "--host",
                host,
                "--token-file",
                str(token),
                "--volume",
                f"{names.volume_root}/{PREFIX}obj",
            ]
            done = subprocess.run(command, capture_output=True, text=True, cwd=ROOT)
            print(done.stdout.strip())
            report(
                f"volumes: Files API {api}, part cap {cap} MB",
                (done.returncode != 0 and "denied" in done.stdout)
                if api == "3.0"
                else done.returncode == 0,
                f"exit {done.returncode}"
                + (", refused as denied" if api == "3.0" else ""),
            )


def lakebase_job(profile: str, names: Names, user: str) -> None:
    """`batten.lakebase` from a serverless job: Lakebase answers only inside the workspace."""
    with tempfile.TemporaryDirectory(prefix="batten-lakebase-") as scratch:
        lakebase_run(profile, names, user, Path(scratch))


def lakebase_run(profile: str, names: Names, user: str, folder: Path) -> None:
    with tarfile.open(folder / "sources.tar.gz", "w:gz") as tar:
        for path in (
            "packages/batten/src",
            "packages/batten-storage/src",
            "packages/batten-local/src",
        ):
            tar.add(
                ROOT / path,
                arcname=path,
                filter=lambda i: None if "__pycache__" in i.name else i,
            )
    info = json.loads(databricks(profile, "postgres", "get-endpoint", names.endpoint))
    config = {
        "host": info["status"]["hosts"]["host"],
        "database": "databricks_postgres",
        "endpoint": names.endpoint,
    }
    (folder / "config.json").write_text(json.dumps(config))
    databricks(profile, "fs", "mkdir", f"dbfs:{names.volume_root}/lakebase")
    for source in ("sources.tar.gz", "config.json"):
        databricks(
            profile,
            "fs",
            "cp",
            str(folder / source),
            f"dbfs:{names.volume_root}/lakebase/{source}",
            "--overwrite",
        )
    entry = f"{names.folders(user)[0]}/lakebase_entry.py"
    databricks(
        profile,
        "workspace",
        "import",
        entry,
        "--file",
        str(PROBES / "lakebase_entry.py"),
        "--format",
        "RAW",
        "--language",
        "PYTHON",
        "--overwrite",
    )
    dependencies = [
        "psycopg[binary]>=3.2",
        "psycopg-pool",
        "databricks-sdk>=0.81.0",
        "certifi",
        "umf-access>=0.10.24,<0.11",
        "umf-codegen>=0.10.24,<0.11",
        "umf-weft>=0.4.57,<0.5",
        "starlette>=1.10,<2",
        "opentelemetry-sdk>=1.45,<2",
    ]
    body = {
        "run_name": f"{PREFIX}lakebase-{names.token}",
        "tasks": [
            {
                "task_key": "probe",
                "environment_key": "p",
                "spark_python_task": {
                    "python_file": entry,
                    "parameters": [f"{names.volume_root}/lakebase"],
                },
            }
        ],
        "environments": [
            {
                "environment_key": "p",
                "spec": {"environment_version": "3", "dependencies": dependencies},
            }
        ],
    }
    run = json.loads(
        databricks(profile, "jobs", "submit", "--no-wait", "--json", json.dumps(body))
    )["run_id"]
    state: dict[str, Any] = {}
    for _ in range(90):
        state = json.loads(databricks(profile, "jobs", "get-run", str(run)))
        if state["state"]["life_cycle_state"] in {
            "TERMINATED",
            "INTERNAL_ERROR",
            "SKIPPED",
        }:
            break
        time.sleep(10)
    else:
        databricks(profile, "jobs", "cancel-run", str(run), check=False)
    task = state["tasks"][0]["run_id"]
    logs = json.loads(
        databricks(profile, "jobs", "get-run-output", str(task), check=False) or "{}"
    ).get("logs", "")
    print(logs)
    lines = [line for line in logs.splitlines() if line.startswith("RESULT ")]
    result = state.get("state", {}).get("result_state")
    report("lakebase: the job succeeded", result == "SUCCESS", result)
    for expected in LAKEBASE_CHECKS:
        found = [line for line in lines if expected in line]
        report(
            f"lakebase: {expected}",
            bool(found) and all(line.startswith("RESULT ok") for line in found),
            found[0][:100] if found else "never ran",
        )


def probe(profile: str, names: Names, user: str, stage: Path) -> None:
    w = WorkspaceClient(profile=profile)
    host = str(w.config.host)
    warehouse = next(x.id for x in w.warehouses.list() if x.name == WAREHOUSE)
    volumes(profile, names, host)
    files_probe(w, names.volume_root, report)
    asyncio.run(secrets_probe(w, names.scope, report))
    sql_probe(w, str(warehouse), names.table, report)
    slow_sql_probe(w, str(warehouse), names.table, report)
    entry = names.folders(user)[0]
    asyncio.run(jobs_probe(w, names.jobs, entry, report))
    run_as_probe(w, names.app, names.jobs, report)
    world = build_world(w, host, names.token, names.table, stage)
    asyncio.run(platform_probe(w, world, names.token, report))
    lakebase_job(profile, names, user)


def attempt(label: str, call: Callable[[], object]) -> None:
    """One cleanup step; a failure is printed and the rest still run."""
    try:
        call()
    except Exception as error:
        print(f"cleanup: {label} failed: {type(error).__name__}", flush=True)


def delete_jobs(w: WorkspaceClient, names: Names) -> None:
    prefixes = (names.jobs, f"{PREFIX}assets-init-{names.token}")
    for job in w.jobs.list():
        name = job.settings.name if job.settings else ""
        if job.job_id and name and name.startswith(prefixes):
            attempt(f"job {name}", lambda j=job.job_id: w.jobs.delete(j))


def job_names(w: WorkspaceClient, names: Names) -> str:
    try:
        return " ".join(j.settings.name or "" for j in w.jobs.list() if j.settings)
    except Exception as error:
        print(f"cleanup: listing jobs failed: {type(error).__name__}", flush=True)
        return names.jobs  # unknown, so reported as left behind


def cleanup(profile: str, names: Names, user: str) -> list[str]:
    w = WorkspaceClient(profile=profile)
    attempt("jobs", lambda: delete_jobs(w, names))
    steps = [
        ("apps", "delete", names.app),
        ("secrets", "delete-scope", names.scope),
        ("postgres", "delete-project", f"projects/{names.project}"),
    ]
    for step in steps:
        check_name(step[2].removeprefix("projects/"))
        databricks(profile, *step, check=False)
    for schema in (names.schema, names.assets):
        for volume in (names.volume, f"{PREFIX}assets-vol-{names.token}"):
            databricks(
                profile,
                "volumes",
                "delete",
                f"{CATALOG}.{schema}.{volume}",
                check=False,
            )
        databricks(
            profile, "schemas", "delete", f"{CATALOG}.{schema}", "--force", check=False
        )
    for folder in names.folders(user):
        databricks(profile, "workspace", "delete", folder, "--recursive", check=False)
    listing = " ".join([
        databricks(profile, "apps", "list", check=False),
        databricks(profile, "secrets", "list-scopes", check=False),
        databricks(profile, "postgres", "list-projects", check=False),
        databricks(profile, "schemas", "list", CATALOG, check=False),
        job_names(w, names),
    ])
    return [
        name
        for name in (
            names.app,
            names.scope,
            names.project,
            names.schema,
            names.assets,
            names.jobs,
        )
        if name in listing
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--run", action="store_true")
    args = parser.parse_args()
    profile = check_profile(args.profile)
    names = Names(secrets.token_hex(3))
    print("\n".join(plan(names)))
    if args.plan:
        return 0
    user = user_name(profile)
    try:
        create(profile, names, user)
        with tempfile.TemporaryDirectory(prefix="batten-platform-") as stage:
            probe(profile, names, user, Path(stage))
    finally:
        left = cleanup(profile, names, user)
        print("left behind:", ", ".join(left) if left else "nothing")
        if left:
            failures.append("left behind: " + ", ".join(left))
    print("FAIL: " + ", ".join(failures) if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
