"""Operator-run check of multi-row actions on the Databricks dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only one resource, a Lakebase Autoscaling
project named `batten-test-actions-<id>`, runs `pytest -m workspace tests/umf_postgres`
against it (the hosted application store, the outbox, lookup, selectors and the stage gate, with
fabricated rows), then deletes the project, including after a failure. Nothing it produces
is committed.

    uv run python scripts/workspace_actions.py --plan     # print what it would create; no calls
    uv run python scripts/workspace_actions.py --run      # create, run, clean up

This exercises the data tier of the hosted application store (roles, grants, `SERIALIZABLE`, advisory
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


ENDPOINT = "projects/{}/branches/production/endpoints/primary"


def create(profile: str, project: str) -> None:
    """A Lakebase Autoscaling project (PostgreSQL 18, which the store family requires)."""
    databricks(
        profile,
        "postgres",
        "create-project",
        check_name(project),
        "--json",
        json.dumps({"spec": {"pg_version": 18, "display_name": project}}),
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


def settings(profile: str, project: str) -> dict[str, str]:
    endpoint = ENDPOINT.format(project)
    info = json.loads(databricks(profile, "postgres", "get-endpoint", endpoint))
    me = json.loads(databricks(profile, "current-user", "me"))
    host = info["status"]["hosts"]["host"]
    address = public_address(host)
    return {
        "profile": profile,
        "endpoint": endpoint,
        "host": host,
        "user": me["userName"],
        "database": "databricks_postgres",
        **({"hostaddr": address} if address else {}),
    }


def cleanup(profile: str, project: str) -> bool:
    databricks(
        profile,
        "postgres",
        "delete-project",
        f"projects/{check_name(project)}",
        check=False,
    )
    for _ in range(12):  # deletion is not instant
        listing = databricks(profile, "postgres", "list-projects", check=False)
        if project not in listing:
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
    instance = f"{PREFIX}actions-{secrets.token_hex(3)}"  # a project id
    print(f"postgres project   {instance}  (Lakebase Autoscaling, PostgreSQL 18)")
    print("then: pytest -m workspace tests/umf_postgres, delete the project")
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
