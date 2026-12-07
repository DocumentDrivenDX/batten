"""Operator-run probes of the PostgreSQL store family on the Databricks dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only resources named `batten-test-stores-<id>`
(a Lakebase database instance, a secret scope holding a fabricated ledger key, and two Apps that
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
from pathlib import Path

PROFILE = "ashlar-dev"
PREFIX = "batten-test-"
ROOT = Path(__file__).resolve().parents[1]


class Names:
    def __init__(self, token: str) -> None:
        self.token = token
        self.instance = f"{PREFIX}stores-{token}"
        self.scope = f"{PREFIX}ledger-{token}"
        self.apps = (f"{PREFIX}stores-{token}-a", f"{PREFIX}stores-{token}-b")

    def all(self) -> list[str]:
        return [self.instance, self.scope, *self.apps]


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
        f"database instance  {names.instance}  (Lakebase, 1 node, smallest capacity)",
        f"secret scope       {names.scope}  with key ledger-hmac (32 fabricated random bytes)",
        f"app                {names.apps[0]}  (created without compute; shares the database; READ on the secret)",
        f"app                {names.apps[1]}  (created without compute; shares the database; READ on the secret)",
        "then: pytest -m workspace tests/stores, a stop and start of the instance, list, delete all four",
    ]


def databricks(profile: str, *args: str, check: bool = True) -> str:
    command = ["databricks", "--profile", check_profile(profile), "-o", "json", *args]
    done = subprocess.run(command, capture_output=True, text=True)
    if check and done.returncode:
        raise RuntimeError(
            f"databricks {args[0]} {args[1]} failed: {done.stderr.strip()[:300]}"
        )
    return done.stdout


def create(profile: str, names: Names, key: str) -> None:
    databricks(
        profile,
        "database",
        "create-database-instance",
        check_name(names.instance),
        "--capacity",
        "CU_1",
        "--node-count",
        "1",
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
                    "name": "database",
                    "database": {
                        "instance_name": names.instance,
                        "database_name": "databricks_postgres",
                        "permission": "CAN_CONNECT_AND_CREATE",
                    },
                },
            ],
        }
        databricks(
            profile, "apps", "create", "--no-compute", "--json", json.dumps(body)
        )


def cycle(profile: str, names: Names) -> None:
    """P4: stop the instance, start it, and let the pytest probe make the first call."""
    for stopped in ("true", "false"):
        databricks(
            profile,
            "database",
            "update-database-instance",
            names.instance,
            "stopped",
            "--json",
            json.dumps({"name": names.instance, "stopped": stopped == "true"}),
        )


def settings(profile: str, names: Names, key: str) -> dict[str, str]:
    """What the pytest probes need, passed as a file (`--workspace-config`), not through the
    environment."""
    info = json.loads(
        databricks(profile, "database", "get-database-instance", names.instance)
    )
    me = json.loads(databricks(profile, "current-user", "me"))
    return {
        "profile": profile,
        "instance": names.instance,
        "host": info["read_write_dns"],
        "user": me["userName"],
        "database": "databricks_postgres",
        "ledger_key": key,
    }


def cleanup(profile: str, names: Names) -> list[str]:
    left: list[str] = []
    steps = [
        ("apps", "delete", names.apps[0]),
        ("apps", "delete", names.apps[1]),
        ("secrets", "delete-scope", names.scope),
        ("database", "delete-database-instance", names.instance, "--force"),
    ]
    for step in steps:
        check_name(step[2])
        databricks(profile, *step, check=False)
    listing = " ".join([
        databricks(profile, "apps", "list", check=False),
        databricks(profile, "secrets", "list-scopes", check=False),
        databricks(profile, "database", "list-database-instances", check=False),
    ])
    left = [name for name in names.all() if name in listing]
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
