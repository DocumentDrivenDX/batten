"""Operator-run probes of the deployed Databricks host as real Apps on the dev workspace.

Accepts only the CLI profile `ashlar-dev` and creates only `batten-test-host-<id>` resources: a
Lakebase project, a secret scope (a fabricated ledger key and a fabricated probe value) and three
Apps. Apps `a` and `b` run the host (`batten.hosting.databricks.__main__`: the identity gate,
permission ledger, store family and realtime relay on Lakebase) with the Studio worker replaced
by a stand-in, plus probe routes (`probes/host_app`). App `c` is the permission approval app.

    uv run python scripts/workspace_host.py --state S up
    uv run python scripts/workspace_host.py --state S --root R stage
    uv run python scripts/workspace_host.py --state S job '[{"do":"provision"}]'
    uv run python scripts/workspace_host.py --state S deploy c a b
    uv run python scripts/workspace_host.py --state S job \
        '[{"do":"cli","argv":["list","--status","pending"]}]'
    uv run python scripts/workspace_host.py --state S job \
        '[{"do":"cli","argv":["approve","ID","--as","user:operator@example.org"]}]'
    uv run python scripts/workspace_host.py --state S deploy a b
    uv run python scripts/workspace_host.py --state S call a /probe/ledger
    uv run python scripts/workspace_host.py --state S down

`embedded-job` (after `stage`, with the same `--root`) stages an embedded release with one declared
job, prints its definitions in the operator's locked environment, provisions its stores and creates
and runs the job. It needs a `--root` that holds no job release yet, and its job creation is refused
for an operator without `servicePrincipal.user` on the App's service principal.

`up` creates everything and writes the names to the state file, so `down` can clean up after a
failed run. `stage` builds the wheels, the release and the source folders under `R` (outside the
checkout, not existing yet) and syncs them. The job provisions the stores schema; Apps `a` and `b`
then submit their permission requests and refuse to start until each is approved, through the
job's `permissions` command or App `c`. `down` deletes everything and lists what is left.
Nothing it produces is committed.

The probe's operator job runs in serverless environment version 3 (Python 3.12) with Batten's
own wheels and their declared dependencies, unpinned, not in the locked `databricks-operator`
profile of ADR-025, which is resolved only for Python 3.11 on Linux x86_64 and macOS arm64; job
attempts on the dev workspace have landed on Linux aarch64 as well as x86_64. No lock check runs;
the job calls `_permissions_cli` and `migrate` directly. This is a limit of the probe, not how an
operator runs these commands."""

from __future__ import annotations

import argparse
import base64
import json
import re
import secrets
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from workspace_host_build import build
from workspace_host_embedded import delete_jobs, embedded_job, job_ids, run_records
from workspace_host_names import SCOPE_KEYS, HostNames, app_info, named, plan
from workspace_host_run import call, deploy, logs, run_job, sync, watch
from workspace_stores import (
    PROFILE,
    ROOT,
    check_name,
    check_profile,
    databricks,
    user_name,
)


def resources(names: HostNames, database: str) -> list[dict[str, Any]]:
    scope = [
        {
            "name": key,
            "secret": {"scope": names.scope, "key": key, "permission": "READ"},
        }
        for key in SCOPE_KEYS
    ]
    postgres = {
        "name": "postgres",
        "postgres": {
            "branch": names.branch,
            "database": database,
            "permission": "CAN_CONNECT_AND_CREATE",
        },
    }
    return [*scope, postgres]


def database_name(profile: str, names: HostNames) -> str:
    """The resource name of the branch's default database (`databricks_postgres`)."""
    listing = json.loads(
        databricks(profile, "postgres", "list-databases", names.branch)
    )
    for item in listing:
        if item["name"].endswith("/databases/databricks-postgres"):
            return str(item["name"])
    return str(listing[0]["name"])


def create(profile: str, names: HostNames) -> None:
    body = {
        "spec": {
            "display_name": check_name(names.project),
            "pg_version": 18,
            "default_endpoint_settings": {"suspend_timeout_duration": "300s"},
        }
    }
    databricks(
        profile, "postgres", "create-project", names.project, "--json", json.dumps(body)
    )
    databricks(profile, "secrets", "create-scope", check_name(names.scope))
    values = {
        "ledger-hmac": base64
        .urlsafe_b64encode(secrets.token_bytes(32))
        .decode()
        .rstrip("="),
        "probe-value": "fabricated-" + secrets.token_hex(8),
    }
    for key, value in values.items():
        databricks(
            profile, "secrets", "put-secret", names.scope, key, "--string-value", value
        )
    database = database_name(profile, names)
    for app in names.apps:
        body = {"name": check_name(app), "resources": resources(names, database)}
        databricks(
            profile,
            "apps",
            "create",
            "--no-compute",
            "--no-wait",
            "--json",
            json.dumps(body),
        )


def cleanup(profile: str, names: HostNames) -> list[str]:
    for app in names.apps:
        databricks(profile, "apps", "delete", check_name(app), check=False)
    delete_jobs(profile, names)
    databricks(profile, "secrets", "delete-scope", check_name(names.scope), check=False)
    databricks(
        profile,
        "postgres",
        "delete-project",
        f"projects/{check_name(names.project)}",
        check=False,
    )
    folder = f"/Workspace/Users/{user_name(profile)}/{check_name(names.folder)}"
    databricks(profile, "workspace", "delete", folder, "--recursive", check=False)
    left: list[str] = []
    for _ in range(12):  # deletion is asynchronous
        left = remaining(profile, names)
        if not left:
            break
        time.sleep(10)
    return left


def remaining(profile: str, names: HostNames) -> list[str]:
    """What still exists, by kind and whole name (the project and the scope share a name and
    prefix the App names, so one substring test over everything would misreport)."""
    kinds = (
        (("apps", "list"), names.apps),
        (("secrets", "list-scopes"), (names.scope,)),
        (("postgres", "list-projects"), (names.project,)),
    )
    left: list[str] = []
    for command, wanted in kinds:
        listing = databricks(profile, *command, check=False)
        for name in wanted:
            if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", listing):
                left.append(f"{command[0]}:{name}")
    folder = f"/Workspace/Users/{user_name(profile)}/{check_name(names.folder)}"
    shown = subprocess.run(
        ["databricks", "--profile", profile, "workspace", "get-status", folder],
        capture_output=True,
    )
    left += [f"folder:{names.folder}"] if shown.returncode == 0 else []
    left += [f"job:{job}" for job in job_ids(profile, names)]
    left += [f"run:{run}" for run in run_records(profile, names)]
    return left


def operate(args: argparse.Namespace, profile: str, names: HostNames) -> int:
    """The commands that act on an existing set of names."""
    rest = args.rest
    if args.command == "stage":
        build(profile, names, args.root)
        sync(profile, names, args.root)
    elif args.command == "deploy":
        for letter in rest:
            print(named(names, letter), deploy(profile, names, named(names, letter)))
    elif args.command == "logs":
        print(
            logs(profile, named(names, rest[0]), int(rest[1]) if len(rest) > 1 else 60)
        )
    elif args.command == "embedded-job":
        return embedded_job(profile, names, args.root)
    elif args.command == "job":
        return run_job(profile, names, json.loads(rest[0]))
    elif args.command == "call":  # LETTER PATH [METHOD [JSON BODY [HEADER=VALUE ...]]]
        letter, path, *more = rest
        body = json.loads(more[1]) if len(more) > 1 else None
        extra = dict(item.split("=", 1) for item in more[2:])
        url = app_info(profile, named(names, letter))["url"]
        print(*call(profile, url, path, more[0] if more else "GET", body, extra))
    elif args.command == "watch":  # LETTER PATH SECONDS
        url = app_info(profile, named(names, rest[0]))["url"]
        watch(profile, url, rest[1], float(rest[2]))
    else:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
        return 1 if left else 0
    return 0


def up(profile: str, names: HostNames, state: Path) -> int:
    """Create the resources. A second `up` would overwrite the state file and orphan the first
    set, so it is refused; a failure or an interrupt deletes what was made."""
    if state.exists():
        print(f"{state} exists: run `down` on it first", file=sys.stderr)
        return 2
    state.write_text(
        json.dumps(asdict(names))
    )  # first, so `down` can find a partial set
    try:
        create(profile, names)
    except BaseException:
        left = cleanup(profile, names)
        print("up failed; left behind:", ", ".join(left) if left else "nothing")
        raise
    print("\n".join(plan(names)))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument(
        "--root", type=Path, help="the staging folder (outside the checkout)"
    )
    commands = (
        "plan",
        "up",
        "stage",
        "deploy",
        "job",
        "embedded-job",
        "call",
        "watch",
        "logs",
        "down",
    )
    parser.add_argument("command", choices=commands)
    parser.add_argument("rest", nargs="*")
    args = parser.parse_args()
    sys.path.append(str(ROOT / "packages/batten-local/src"))
    profile = check_profile(args.profile)
    if args.command in {"plan", "up"}:
        names = HostNames(secrets.token_hex(3))
        if args.command == "up":
            return up(profile, names, args.state)
        print("\n".join(plan(names)))
        return 0
    return operate(args, profile, HostNames(**json.loads(args.state.read_text())))


if __name__ == "__main__":
    sys.exit(main())
