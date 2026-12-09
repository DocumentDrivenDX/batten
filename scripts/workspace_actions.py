"""Operator-run check of multi-row actions on the Databricks dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only one resource, a Lakebase database
instance named `batten-test-actions-<id>`, runs `pytest -m workspace tests/umf_postgres`
against it (the hosted worker, the outbox, lookup, selectors and the stage gate, with
fabricated rows), then deletes the instance, including after a failure. Nothing it produces
is committed.

    uv run python scripts/workspace_actions.py --plan     # print what it would create; no calls
    uv run python scripts/workspace_actions.py --run      # create, run, clean up

This exercises the data tier of the hosted worker (roles, grants, `SERIALIZABLE`, advisory
locks, the outbox) on Lakebase. It does not deploy a Databricks App."""

from __future__ import annotations

import argparse
import json
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from workspace_stores import PREFIX, ROOT, check_name, check_profile, databricks

PROFILE = "ashlar-dev"


def create(profile: str, instance: str) -> None:
    """Lakebase here is PostgreSQL 16 whatever is asked for; the test says so in its output."""
    databricks(
        profile,
        "database",
        "create-database-instance",
        check_name(instance),
        "--capacity",
        "CU_1",
        "--node-count",
        "1",
    )


def public_address(host: str) -> str | None:
    """The address of `host` when the local resolver cannot resolve it (a private-link name
    that a tunnel's resolver does not forward), asked of a public resolver. The connection
    still verifies the host name, so only where it connects changes."""
    try:
        socket.getaddrinfo(host, 5432)
        return None
    except OSError:
        pass
    found = subprocess.run(
        ["nslookup", host, "8.8.8.8"], capture_output=True, text=True
    ).stdout
    addresses = [
        line.split()[-1]
        for line in found.splitlines()
        if line.startswith("Address:") and "#" not in line
    ]
    return addresses[-1] if addresses else None


def settings(profile: str, instance: str) -> dict[str, str]:
    info = json.loads(
        databricks(profile, "database", "get-database-instance", instance)
    )
    me = json.loads(databricks(profile, "current-user", "me"))
    host = info["read_write_dns"]
    address = public_address(host)
    return {
        "profile": profile,
        "instance": instance,
        "host": host,
        "user": me["userName"],
        "database": "databricks_postgres",
        **({"hostaddr": address} if address else {}),
    }


def cleanup(profile: str, instance: str) -> bool:
    databricks(
        profile,
        "database",
        "delete-database-instance",
        check_name(instance),
        "--purge",
        check=False,
    )
    for _ in range(12):  # deletion is not instant
        listing = databricks(
            profile, "database", "list-database-instances", check=False
        )
        if instance not in listing:
            return False
        time.sleep(10)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--run", action="store_true")
    args = parser.parse_args()
    profile = check_profile(args.profile)
    instance = f"{PREFIX}actions-{secrets.token_hex(3)}"
    print(f"database instance  {instance}  (Lakebase, 1 node, smallest capacity)")
    print("then: pytest -m workspace tests/umf_postgres, delete the instance")
    if args.plan:
        return 0
    code = 1
    try:
        create(profile, instance)
        with tempfile.TemporaryDirectory(prefix="batten-workspace-") as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps(settings(profile, instance)))
            config.chmod(0o600)
            done = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-m",
                    "workspace",
                    "tests/umf_postgres",
                    "-q",
                    "--workspace-config",
                    str(config),
                ],
                cwd=ROOT,
            )
        code = done.returncode
    finally:
        print("left behind:", instance if cleanup(profile, instance) else "nothing")
    print("PASS" if code == 0 else "FAIL")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
