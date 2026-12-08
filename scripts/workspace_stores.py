"""Operator-run probes of the PostgreSQL store family on the Databricks dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only resources named `batten-test-stores-<id>`
(a Lakebase Autoscaling project, a secret scope holding a fabricated ledger key, and two Apps that
share the database), runs `pytest -m workspace tests/stores`, then lists and deletes everything
it made, including after a failure. Nothing it produces is committed.

    uv run python scripts/workspace_stores.py --plan     # print what it would create; no calls
    uv run python scripts/workspace_stores.py --run      # create, probe, clean up

Covered: P1 (roles and grants as the provisioning identity), P2 (verify-full with the system
roots), P3 (a per-connection credential that outlives one token), P4 (first call after the
instance is stopped and started), P5 (which vector extension and schema), P7 (no prepared
statements). P6, P8 and P9 need a deployable probe app and are not covered by this script."""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROFILE = "ashlar-dev"
PREFIX = "batten-test-"
ROOT = Path(__file__).resolve().parents[1]


class Names:
    def __init__(self, token: str) -> None:
        self.token = token
        self.project = f"{PREFIX}stores-{token}"
        self.scope = f"{PREFIX}ledger-{token}"
        self.apps = (f"{PREFIX}stores-{token}-a", f"{PREFIX}stores-{token}-b")
        self.branch = f"projects/{self.project}/branches/production"
        self.endpoint = f"{self.branch}/endpoints/primary"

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
        "then: pytest -m workspace tests/stores, wait for the endpoint to suspend, list, delete all four",
    ]


def databricks(profile: str, *args: str, check: bool = True) -> str:
    command = ["databricks", "--profile", check_profile(profile), "-o", "json", *args]
    done = subprocess.run(command, capture_output=True, text=True)
    if check and done.returncode:
        raise RuntimeError(
            f"databricks {args[0]} {args[1]} failed: {done.stderr.strip()[:300]}"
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
    left: list[str] = names.all()
    for _ in range(12):  # deletion is asynchronous
        listing = " ".join([
            databricks(profile, "apps", "list", check=False),
            databricks(profile, "secrets", "list-scopes", check=False),
            databricks(profile, "postgres", "list-projects", check=False),
        ])
        left = [name for name in names.all() if name in listing]
        if not left:
            break
        time.sleep(10)
    return left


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
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    code = 1
    try:
        create(profile, names, key)
        with tempfile.TemporaryDirectory(prefix="batten-workspace-") as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps(settings(profile, names, key)))
            config.chmod(0o600)
            base = [
                sys.executable,
                "-m",
                "pytest",
                "-m",
                "workspace",
                "tests/stores",
                "-q",
            ]
            first = subprocess.run([*base, "--workspace-config", str(config)], cwd=ROOT)
            cycle(profile, names)
            again = [
                *base,
                "--workspace-config",
                str(config),
                "-k",
                "first_call_after_restart",
            ]
            second = subprocess.run(again, cwd=ROOT)
        code = first.returncode or second.returncode
    finally:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
    print("PASS" if code == 0 else "FAIL")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
