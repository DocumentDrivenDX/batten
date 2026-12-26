"""Operator-run probes of the PostgreSQL store family on the Databricks dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only resources named `batten-test-stores-<id>`
(a Lakebase Autoscaling project, a secret scope holding a fabricated ledger key, and two Apps that
share the database), runs `pytest -m workspace tests/stores`, then lists and deletes everything
it made, including after a failure. Nothing it produces is committed.

    uv run python scripts/workspace_stores.py --plan     # print what it would create; no calls
    uv run python scripts/workspace_stores.py --run      # create, probe from this machine, clean up
    uv run python scripts/workspace_stores.py --job      # same, but pytest runs in a serverless
                                                         # job inside the workspace (needed when
                                                         # Lakebase is private-linked)

Covered: P1 (roles and grants as the provisioning identity), P2 (verify-full against Batten's
default roots, the certifi bundle), P3 (a per-connection credential that outlives one token), P4
(first call after the instance is stopped and started), P5 (which vector extension and schema),
P7 (no prepared statements). P6, P8 and P9 need a deployable probe app and are not covered by
this script."""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

PROFILE = "ashlar-dev"
PREFIX = "batten-test-"
CATALOG = "dev"
ENDED = {"TERMINATED", "SKIPPED", "INTERNAL_ERROR"}
ROOT = Path(__file__).resolve().parents[1]


class Names:
    def __init__(self, token: str) -> None:
        self.token = token
        self.project = f"{PREFIX}stores-{token}"
        self.scope = f"{PREFIX}ledger-{token}"
        self.apps = (f"{PREFIX}stores-{token}-a", f"{PREFIX}stores-{token}-b")
        self.branch = f"projects/{self.project}/branches/production"
        self.endpoint = f"{self.branch}/endpoints/primary"
        self.schema = f"batten_test_stores_{token}"
        self.volume_dir = f"/Volumes/{CATALOG}/{self.schema}/scratch"
        self.entry_dir = f"/Workspace/Users/{{user}}/{PREFIX}stores-{token}"

    def all(self) -> list[str]:
        return [self.project, self.scope, *self.apps]


def check_profile(profile: str) -> str:
    if profile != PROFILE:
        raise SystemExit(f"refused: only the {PROFILE} profile may be used")
    return profile


def check_name(name: str) -> str:
    if not name.startswith(PREFIX):
        raise SystemExit(f"refused: {name} is not a {PREFIX}* resource")
    return name


def plan(names: Names) -> list[str]:
    return [
        f"Lakebase project   {names.project}  (Autoscaling, default branch and endpoint, 60 s suspend)",
        f"secret scope       {names.scope}  with key ledger-hmac (32 fabricated random bytes)",
        f"app                {names.apps[0]}  (created without compute; shares the database; READ on the secret)",
        f"app                {names.apps[1]}  (created without compute; shares the database; READ on the secret)",
        f"(--job) schema    {CATALOG}.{names.schema} with volume scratch, and a one-time serverless run",
        "then: pytest -m workspace tests/stores, wait for the endpoint to suspend, list, delete all four",
    ]


def databricks(profile: str, *args: str, check: bool = True) -> str:
    command = ["databricks", "--profile", check_profile(profile), "-o", "json", *args]
    done = subprocess.run(command, capture_output=True, text=True)
    if check and done.returncode:
        detail = "\n".join(
            line
            for line in done.stderr.splitlines()
            if not line.startswith(("Profile:", "Host:", "Auth type:"))
        )
        raise RuntimeError(
            f"databricks {args[0]} {args[1]} failed: {detail.strip()[:300]}"
        )
    return done.stdout


def database_name(profile: str, names: Names) -> str:
    """The resource name of the branch's default database (`databricks_postgres`)."""
    listing = json.loads(
        databricks(profile, "postgres", "list-databases", names.branch)
    )
    for item in listing:
        if item["name"].endswith("/databases/databricks-postgres"):
            return str(item["name"])
    return str(listing[0]["name"])


def create(profile: str, names: Names, key: str) -> None:
    body = {
        "spec": {
            "display_name": check_name(names.project),
            "pg_version": 18,
            "default_endpoint_settings": {"suspend_timeout_duration": "60s"},
        }
    }
    databricks(
        profile,
        "postgres",
        "create-project",
        names.project,
        "--json",
        json.dumps(body),
    )
    databricks(profile, "secrets", "create-scope", check_name(names.scope))
    databricks(
        profile,
        "secrets",
        "put-secret",
        names.scope,
        "ledger-hmac",
        "--string-value",
        key,
    )
    database = database_name(profile, names)
    for app in names.apps:
        body = {
            "name": check_name(app),
            "resources": [
                {
                    "name": "ledger-key",
                    "secret": {
                        "scope": names.scope,
                        "key": "ledger-hmac",
                        "permission": "READ",
                    },
                },
                {
                    "name": "postgres",
                    "postgres": {
                        "branch": names.branch,
                        "database": database,
                        "permission": "CAN_CONNECT_AND_CREATE",
                    },
                },
            ],
        }
        databricks(
            profile,
            "apps",
            "create",
            "--no-compute",
            "--no-wait",
            "--json",
            json.dumps(body),
        )


def endpoint_state(profile: str, names: Names) -> str:
    info = json.loads(databricks(profile, "postgres", "get-endpoint", names.endpoint))
    return str(info["status"]["current_state"])


def cycle(profile: str, names: Names) -> None:
    """P4: wait until the endpoint has suspended (IDLE) so the next call starts it cold."""
    for _ in range(40):
        if endpoint_state(profile, names) == "IDLE":
            return
        time.sleep(15)
    raise RuntimeError("the endpoint did not suspend in ten minutes")


def settings(profile: str, names: Names, key: str) -> dict[str, str]:
    """What the pytest probes need, passed as a file (`--workspace-config`), not through the
    environment."""
    info = json.loads(databricks(profile, "postgres", "get-endpoint", names.endpoint))
    me = json.loads(databricks(profile, "current-user", "me"))
    return {
        "profile": profile,
        "project": names.project,
        "endpoint": names.endpoint,
        "host": info["status"]["hosts"]["host"],
        "user": me["userName"],
        "database": "databricks_postgres",
        "ledger_key": key,
    }


def user_name(profile: str) -> str:
    return str(json.loads(databricks(profile, "current-user", "me"))["userName"])


def job_files(folder: Path, config: dict[str, str]) -> Path:
    """The source archive and config that the job reads from the volume."""
    archive = folder / "sources.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for path in (
            "packages/batten/src",
            "packages/batten-storage/src",
            "packages/batten-local/src",
            "packages/batten-tether/src",
            "examples/approval-desk/src",
            "examples/approval-desk/model",
            "tests/stores",
        ):
            tar.add(ROOT / path, arcname=path, filter=_skip_caches)
        relational = "tests/relational/test_workspace_tables.py"
        tar.add(ROOT / relational, arcname=relational)
    (folder / "config.json").write_text(json.dumps(config))
    return archive


def _skip_caches(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if "__pycache__" in info.name else info


def job_setup(profile: str, names: Names, folder: Path) -> None:
    full = f"{CATALOG}.{names.schema}"
    databricks(profile, "schemas", "create", names.schema, CATALOG)
    databricks(
        profile, "volumes", "create", CATALOG, names.schema, "scratch", "MANAGED"
    )
    for source in (folder / "sources.tar.gz", folder / "config.json"):
        target = f"dbfs:{names.volume_dir}/{source.name}"
        databricks(profile, "fs", "cp", str(source), target, "--overwrite")
    entry = names.entry_dir.format(user=user_name(profile))
    databricks(profile, "workspace", "mkdirs", entry)
    databricks(
        profile,
        "workspace",
        "import",
        f"{entry}/job_entry.py",
        "--file",
        str(ROOT / "scripts/probes/job_entry.py"),
        "--format",
        "RAW",
        "--language",
        "PYTHON",
    )
    print(f"scratch volume     {full}.scratch; entry script {entry}")


def job_run(profile: str, names: Names, *pytest_args: str) -> int:
    body = {
        "run_name": f"{PREFIX}stores-{names.token}",
        "tasks": [
            {
                "task_key": "probe",
                "environment_key": "probe",
                "spark_python_task": {
                    "python_file": f"{names.entry_dir.format(user=user_name(profile))}/job_entry.py",
                    "parameters": [names.volume_dir, *pytest_args],
                },
            }
        ],
        "environments": [
            {
                "environment_key": "probe",
                "spec": {
                    "environment_version": "3",
                    "dependencies": [
                        "pytest",
                        "pytest-asyncio",
                        "psycopg[binary]",
                        "psycopg-pool",
                        "novirhiza-tether[postgres]==0.4.2",
                        "novirhiza-tether-web-api==0.4.2",
                        "databricks-sdk>=0.81.0",
                        "certifi",
                        "umf-access>=0.10.24,<0.11",
                        "umf-codegen>=0.10.24,<0.11",
                        "umf-weft>=0.4.57,<0.5",
                        "starlette>=1.10,<2",
                        "uvicorn>=0.54,<1",
                        "opentelemetry-sdk>=1.45,<2",
                        "opentelemetry-instrumentation-psycopg>=0.66b2",
                    ],
                },
            }
        ],
    }
    # Without --no-wait the CLI prints no run when the job fails, and its log would be lost.
    submitted = databricks(
        profile, "jobs", "submit", "--no-wait", "--json", json.dumps(body)
    )
    run_id = json.loads(submitted)["run_id"]
    while True:
        run = json.loads(databricks(profile, "jobs", "get-run", str(run_id)))
        if run["state"]["life_cycle_state"] in ENDED:
            break
        time.sleep(10)
    task = run["tasks"][0]["run_id"]
    out = json.loads(
        databricks(profile, "jobs", "get-run-output", str(task), check=False) or "{}"
    )
    print(out.get("logs") or out.get("error") or json.dumps(out)[:2000])
    print(out.get("error_trace", "")[:2000])
    return 0 if run["state"].get("result_state") == "SUCCESS" else 1


def cleanup(profile: str, names: Names) -> list[str]:
    steps = [
        ("apps", "delete", names.apps[0]),
        ("apps", "delete", names.apps[1]),
        ("secrets", "delete-scope", names.scope),
        ("postgres", "delete-project", f"projects/{names.project}"),
    ]
    for step in steps:
        check_name(step[2].removeprefix("projects/"))
        databricks(profile, *step, check=False)
    full = f"{CATALOG}.{names.schema}"
    if names.schema.startswith("batten_test_stores_"):
        databricks(profile, "volumes", "delete", f"{full}.scratch", check=False)
        databricks(profile, "schemas", "delete", full, "--force", check=False)
        entry = names.entry_dir.format(user=user_name(profile))
        databricks(profile, "workspace", "delete", entry, "--recursive", check=False)
    left: list[str] = names.all()
    for _ in range(12):  # deletion is asynchronous
        listing = " ".join([
            databricks(profile, "apps", "list", check=False),
            databricks(profile, "secrets", "list-scopes", check=False),
            databricks(profile, "postgres", "list-projects", check=False),
            databricks(profile, "schemas", "list", CATALOG, check=False),
        ])
        left = [name for name in [*names.all(), names.schema] if name in listing]
        if not left:
            break
        time.sleep(10)
    return left


def run_in_workspace(profile: str, names: Names, folder: Path, key: str) -> int:
    job_files(folder, {**settings(profile, names, key), "profile": ""})
    job_setup(profile, names, folder)
    first = job_run(profile, names)
    cycle(profile, names)
    second = job_run(profile, names, "-k", "first_call_after_restart")
    return first or second


def run_here(profile: str, names: Names, config: Path) -> int:
    base = [
        sys.executable,
        "-m",
        "pytest",
        "-m",
        "workspace",
        "tests/stores",
        "tests/relational/test_workspace_tables.py",
        "-q",
    ]
    first = subprocess.run([*base, "--workspace-config", str(config)], cwd=ROOT)
    cycle(profile, names)
    again = [*base, "--workspace-config", str(config), "-k", "first_call_after_restart"]
    return first.returncode or subprocess.run(again, cwd=ROOT).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--job", action="store_true")
    args = parser.parse_args()
    profile = check_profile(args.profile)
    names = Names(secrets.token_hex(3))
    print("\n".join(plan(names)))
    if args.plan:
        return 0
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    code = 1
    try:
        create(profile, names, key)
        with tempfile.TemporaryDirectory(prefix="batten-workspace-") as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps(settings(profile, names, key)))
            config.chmod(0o600)
            if args.job:
                code = run_in_workspace(profile, names, Path(folder), key)
            else:
                code = run_here(profile, names, config)
    finally:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
    print("PASS" if code == 0 else "FAIL")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
