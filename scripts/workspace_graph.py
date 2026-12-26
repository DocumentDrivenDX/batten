"""Operator-run probe of the Truss graph provider on a Databricks Lakebase project.

Accepts only the CLI profile `ashlar-dev`. Creates only resources named `batten-test-graph-<id>`
(one Lakebase Autoscaling project, a scratch schema with a volume, a workspace folder for the
entry script, and one serverless job run), runs `probes/graph_entry.py` in that job (Lakebase
answers only inside the workspace), then lists and deletes everything it made, including after a
failure. Nothing it produces is committed, and no credential is written to a file: the job mints
its own short-lived tokens.

    export PYTHONPATH=scripts
    uv run python scripts/workspace_graph.py --plan
    uv run python scripts/workspace_graph.py --run

The probe prints `RESULT ok|FAIL <name>` lines and this script exits 1 if one fails or is missing,
so the claims in docs/services.json that name this script are asserted here, not observed by
hand. The job installs `pybun` (the Bun runtime as a PyPI wheel) because Truss's catalog
preparation needs Bun and a serverless job has none."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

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
PROBE = ROOT / "scripts/probes/graph_entry.py"
EXPECTED = (
    "bun on the host",
    "connect as the owner",
    "a password login role other than the owner",
    "provision_graph",
    "put nodes and an edge",
    "a repeated request id replays",
    "get node",
    "get edge",
    "traversal in",
    "traversal out",
    "precondition conflict: put absent on an existing key",
    "precondition conflict: put at a stale version",
    "precondition conflict: delete a node that has edges",
    "update at the current version",
    "delete edge then node",
    "binding: the runtime role writes and reads the graph",
    "binding: the runtime role cannot alter a Truss table",
    "binding: the runtime role cannot drop a Truss table",
    "binding: the runtime role cannot create a table in the truss schema",
    "binding: the runtime role cannot drop the truss schema",
    "provision_graph again is refused and changes nothing",
)
DEPENDENCIES = [
    "psycopg[binary]==3.3.7",
    "databricks-sdk>=0.81.0",
    "certifi",
    "umf-truss==0.3.0",
    "umf-weft==0.4.59",
    "pybun==1.4.2",
    # what `batten.hosting.databricks` imports (the stores probe's list)
    "psycopg-pool",
    "umf-access>=0.10.15,<0.11",
    "umf-codegen>=0.10.15,<0.11",
    "starlette>=1.10,<2",
    "uvicorn>=0.54,<1",
    "opentelemetry-sdk>=1.45,<2",
    "opentelemetry-instrumentation-psycopg>=0.66b2",
]


class Names:
    def __init__(self, token: str) -> None:
        self.token = token
        self.project = f"{PREFIX}graph-{token}"
        self.branch = f"projects/{self.project}/branches/production"
        self.endpoint = f"{self.branch}/endpoints/primary"
        self.schema = f"batten_test_graph_{token}"
        self.volume = f"/Volumes/{CATALOG}/{self.schema}/scratch"
        self.folder = f"/Workspace/Users/{{user}}/{PREFIX}graph-{token}"

    def all(self) -> list[str]:
        return [self.project, self.schema]


def plan(names: Names) -> list[str]:
    return [
        f"Lakebase project  {names.project}  (Autoscaling, 60 s suspend)",
        f"schema            {CATALOG}.{names.schema} with volume scratch (sources and config)",
        f"workspace folder  {names.folder} (entry script)",
        "one serverless job run: install Truss with Bun, provision, operate, report",
        "then: list and delete all of it",
    ]


def create(profile: str, names: Names) -> None:
    body = {
        "spec": {
            "display_name": check_name(names.project),
            "pg_version": 18,
            "enable_pg_native_login": True,  # a password login role for the runtime probe
            "default_endpoint_settings": {"suspend_timeout_duration": "60s"},
        }
    }
    databricks(
        profile, "postgres", "create-project", names.project, "--json", json.dumps(body)
    )


def wait_active(profile: str, names: Names) -> None:
    for _ in range(40):
        info = json.loads(
            databricks(profile, "postgres", "get-endpoint", names.endpoint, check=False)
            or "{}"
        )
        if info.get("status", {}).get("current_state") == "ACTIVE":
            return
        time.sleep(10)
    raise RuntimeError("the endpoint did not become ACTIVE in ten minutes")


def upload(profile: str, names: Names, folder: Path) -> str:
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
    user = user_name(profile)
    config = {
        "host": info["status"]["hosts"]["host"],
        "database": "databricks_postgres",
        "endpoint": names.endpoint,
        "user": user,
    }
    (folder / "config.json").write_text(json.dumps(config))
    databricks(profile, "schemas", "create", names.schema, CATALOG)
    databricks(
        profile, "volumes", "create", CATALOG, names.schema, "scratch", "MANAGED"
    )
    for source in ("sources.tar.gz", "config.json"):
        databricks(
            profile,
            "fs",
            "cp",
            str(folder / source),
            f"dbfs:{names.volume}/{source}",
            "--overwrite",
        )
    entry = names.folder.format(user=user)
    databricks(profile, "workspace", "mkdirs", entry)
    databricks(
        profile,
        "workspace",
        "import",
        f"{entry}/graph_entry.py",
        "--file",
        str(PROBE),
        "--format",
        "RAW",
        "--language",
        "PYTHON",
        "--overwrite",
    )
    return f"{entry}/graph_entry.py"


def run_job(profile: str, names: Names, entry: str) -> tuple[str, str]:
    body = {
        "run_name": f"{PREFIX}graph-{names.token}",
        "tasks": [
            {
                "task_key": "probe",
                "max_retries": 0,  # a retry would meet the installation the first run made
                "environment_key": "p",
                "spark_python_task": {
                    "python_file": entry,
                    "parameters": [names.volume],
                },
            }
        ],
        "environments": [
            {
                "environment_key": "p",
                "spec": {"environment_version": "3", "dependencies": DEPENDENCIES},
            }
        ],
    }
    run = json.loads(
        databricks(profile, "jobs", "submit", "--no-wait", "--json", json.dumps(body))
    )["run_id"]
    state: dict[str, Any] = {}
    for _ in range(120):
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
    out = json.loads(
        databricks(profile, "jobs", "get-run-output", str(task), check=False) or "{}"
    )
    listing = databricks(profile, "fs", "ls", f"dbfs:{names.volume}", check=False)
    files = sorted(n for n in re.findall(r"out-\d+(?:-fault)?\.txt", listing))
    print("volume:", " ".join(files) or listing[:300])
    logs = "".join(
        f"== {f}\n" + cat(profile, f"dbfs:{names.volume}/{f}") for f in files
    )
    if not logs:  # the probe wrote nothing: show what the job reported
        logs = str(out.get("error", "")) + "\n" + str(out.get("logs", ""))[:1500]
    return logs, str(state.get("state", {}).get("result_state"))


def cat(profile: str, path: str) -> str:
    """A volume file as text (the `-o json` of `databricks()` does not suit `fs cat`)."""
    done = subprocess.run(
        ["databricks", "--profile", check_profile(profile), "fs", "cat", path],
        capture_output=True,
        text=True,
    )
    return done.stdout or done.stderr[:300]


def cleanup(profile: str, names: Names) -> list[str]:
    check_name(names.project)
    databricks(
        profile, "postgres", "delete-project", f"projects/{names.project}", check=False
    )
    full = f"{CATALOG}.{names.schema}"
    databricks(profile, "volumes", "delete", f"{full}.scratch", check=False)
    databricks(profile, "schemas", "delete", full, "--force", check=False)
    entry = names.folder.format(user=user_name(profile))
    databricks(profile, "workspace", "delete", entry, "--recursive", check=False)
    left: list[str] = names.all()
    for _ in range(12):  # deletion is asynchronous
        listing = " ".join([
            databricks(profile, "postgres", "list-projects", check=False),
            databricks(profile, "schemas", "list", CATALOG, check=False),
        ])
        left = [name for name in names.all() if name in listing]
        if not left:
            break
        time.sleep(10)
    return left


def judge(logs: str, result: str) -> list[str]:
    """What failed: a RESULT line that is not ok, an expected check that never ran, or a job
    that did not succeed. The checks are asserted by the probe; this only counts them."""
    lines = [line for line in logs.splitlines() if line.startswith("RESULT ")]
    bad = [line for line in lines if not line.startswith("RESULT ok")]
    if bad:  # the probe stops at its first blocker, so later checks are not reached, not failed
        return bad + ([] if result == "SUCCESS" else [f"job result {result}"])
    missing = [
        f"never ran: {name}"
        for name in EXPECTED
        if not any(f" {name} " in f"{line} " for line in lines)
    ]
    return missing + ([] if result == "SUCCESS" else [f"job result {result}"])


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
    problems: list[str] = ["the run did not finish"]
    try:
        create(profile, names)
        wait_active(profile, names)
        with tempfile.TemporaryDirectory(prefix="batten-graph-") as folder:
            entry = upload(profile, names, Path(folder))
        logs, result = run_job(profile, names, entry)
        print(logs)
        problems = judge(logs, result)
    finally:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
    print("\n".join(problems))
    print("PASS" if not problems else "FAIL")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
