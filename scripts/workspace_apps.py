"""Operator-run probes of the PostgreSQL stores from inside a Databricks App on the dev workspace.

Accepts only the CLI profile `ashlar-dev` and creates only `batten-test-stores-<id>` resources:
the same Lakebase project, secret scope and two Apps that `workspace_stores.py` makes (the Apps
carry the database as a resource), then deploys `probes/stores_app` to app `a`, runs `/diag` (what
the app's service principal can do on Lakebase) and, with `--pytest`, the store tests as that
principal. It lists and deletes everything it made, including after a failure.

    uv run python scripts/workspace_apps.py --plan
    uv run python scripts/workspace_apps.py --diag
    uv run python scripts/workspace_apps.py --pytest      # diag, then the store tests in the app"""

from __future__ import annotations

import argparse
import base64
import json
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from workspace_stores import (
    PROFILE,
    ROOT,
    Names,
    check_profile,
    cleanup,
    create,
    databricks,
    job_files,
    job_run,
    job_setup,
    settings,
    user_name,
)

SOURCE = ROOT / "scripts/probes/stores_app"
TARGETS = [
    f"tests/stores/test_{name}.py"
    for name in (
        "message_store",
        "notify_store",
        "realtime_store",
        "vector_store",
        "binding_store",
        "platform_ledger",
        "concurrency",
    )
]
INI = """[pytest]
markers =
    workspace: runs against the Databricks dev workspace
    integration: runs against a PostgreSQL server
asyncio_mode = auto
asyncio_default_fixture_loop_scope = function
pythonpath = stubs packages/batten-storage/src packages/batten/src packages/batten-local/src examples/approval-desk/src tests/stores
"""
STUB = (
    "def get_server(*args, **kwargs):\n    raise RuntimeError('no local server here')\n"
)


def plan(names: Names) -> list[str]:
    return [
        f"Lakebase project   {names.project}  (as workspace_stores.py)",
        f"secret scope       {names.scope}",
        f"app                {names.apps[0]}  (deployed with probes/stores_app; its service principal is the runtime login)",
        f"app                {names.apps[1]}  (created without compute, deleted again)",
        "then: GET /diag, optionally POST /pytest and poll /result, delete everything",
    ]


def stage(folder: Path, config: dict[str, str]) -> None:
    """The app's source: the probe server, requirements, the test sources and the config."""
    for name in ("app.yaml", "requirements.txt"):
        shutil.copy(SOURCE / name, folder / name)
    # Not a .py in the repository because it reads the environment; the app's own entry point.
    shutil.copy(SOURCE / "app.py.template", folder / "app.py")
    archive = job_files(folder, config)
    with tarfile.open(archive) as bundle:
        bundle.extractall(folder, filter="data")
    archive.unlink()
    (folder / "pytest.ini").write_text(INI)
    (folder / "targets.json").write_text(json.dumps(TARGETS))
    stub = folder / "stubs" / "pgserver"
    stub.mkdir(parents=True)
    (stub / "__init__.py").write_text("")
    (stub / "postgres_server.py").write_text(STUB)


def deploy(profile: str, names: Names, folder: Path) -> str:
    app = names.apps[0]
    path = (
        names.entry_dir.format(user=user_name(profile)) + "/app"
    )  # removed by cleanup
    subprocess.run(
        ["databricks", "--profile", profile, "sync", str(folder), path, "--full"],
        check=True,
        capture_output=True,
    )
    databricks(profile, "apps", "start", app, check=False)
    try:
        databricks(profile, "apps", "deploy", app, "--source-code-path", path)
    except RuntimeError:
        logs = subprocess.run(
            [
                "databricks",
                "--profile",
                profile,
                "apps",
                "logs",
                app,
                "--tail-lines",
                "80",
            ],
            capture_output=True,
            text=True,
        )
        print((logs.stdout + logs.stderr)[-5000:])
        raise
    return str(json.loads(databricks(profile, "apps", "get", app))["url"])


def call(profile: str, url: str, path: str, method: str = "GET") -> dict[str, object]:
    token = json.loads(databricks(profile, "auth", "token"))["access_token"]
    request = urllib.request.Request(
        url + path,
        method=method,
        data=b"" if method == "POST" else None,
    )
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    for _ in range(30):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                result: dict[str, object] = json.loads(response.read(1_000_000))
                return result
        except Exception as error:
            print(f"waiting: {type(error).__name__}")
            time.sleep(10)
    raise RuntimeError("the app did not answer")


def provision(profile: str, names: Names, key: str, client_id: str) -> int:
    """The operator's side, from a serverless job (the endpoint resolves only inside the
    workspace): a migrated template the app's login may clone, and CREATEDB for that login."""
    roles = json.loads(databricks(profile, "postgres", "list-roles", names.branch))
    found = [
        item["name"]
        for item in roles
        if client_id in json.dumps(item.get("status", item.get("spec", {})))
    ]
    if not found:
        raise RuntimeError(
            f"no Lakebase role for the app's client id in {names.branch}"
        )
    role = found[0]
    databricks(
        profile,
        "postgres",
        "update-role",
        role,
        "spec.attributes.createdb",
        "--json",
        '{"spec": {"attributes": {"createdb": true}}}',
    )
    with tempfile.TemporaryDirectory(prefix="batten-app-job-") as scratch:
        folder = Path(scratch)
        config = {
            **settings(profile, names, key),
            "profile": "",
            "app_login": client_id,
        }
        job_files(folder, config)
        job_setup(profile, names, folder)
        return job_run(profile, names, "-k", "provision_the_app_login")


def run(profile: str, names: Names, key: str, with_tests: bool) -> int:
    with tempfile.TemporaryDirectory(prefix="batten-app-") as scratch:
        folder = Path(scratch)
        config = {**settings(profile, names, key), "profile": "", "provisioned": "1"}
        stage(folder, config)
        url = deploy(profile, names, folder)
        print("app url", url)
        report = call(profile, url, "/diag")
        print(json.dumps(report, indent=2))
        if not with_tests:
            return 0 if report.get("connected") else 1
        if not report.get("connected"):
            return 1
        info = json.loads(databricks(profile, "apps", "get", names.apps[0]))
        if provision(profile, names, key, str(info["service_principal_client_id"])):
            return 1
        call(profile, url, "/pytest", "POST")
        while True:
            state = call(profile, url, "/result")
            if not state["running"]:
                break
            time.sleep(20)
        print(state["tail"])
        return 0 if state["code"] == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--diag", action="store_true")
    mode.add_argument("--pytest", action="store_true")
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
        code = run(profile, names, key, args.pytest)
    finally:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
    print("PASS" if code == 0 else "FAIL")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
