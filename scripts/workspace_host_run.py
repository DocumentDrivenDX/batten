"""Sync, deploy and call the host probe Apps; run the operator job (`workspace_host.py`)."""

from __future__ import annotations

import http.client
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from workspace_host_names import (
    COMPONENTS,
    SCHEMA,
    SUFFIXES,
    HostNames,
    app_info,
    remote,
    workspace,
)
from workspace_stores import databricks

RUN_SECONDS = 1800


def sync(profile: str, names: HostNames, root: Path) -> None:
    path = remote(profile, names)
    databricks(profile, "workspace", "mkdirs", path)
    for old in (
        "wheels",
        *(f for f in SUFFIXES),
        "job",
    ):  # a stale wheel would be installed too
        databricks(
            profile, "workspace", "delete", f"{path}/{old}", "--recursive", check=False
        )
    databricks(profile, "workspace", "import-dir", str(root), path, "--overwrite")


def deploy(profile: str, names: HostNames, app: str) -> str:
    databricks(profile, "apps", "start", app, check=False)
    try:
        databricks(
            profile,
            "apps",
            "deploy",
            app,
            "--source-code-path",
            f"{remote(profile, names)}/{app[-1]}",
        )
    except RuntimeError as error:
        return f"deploy failed: {error}"
    return "deployed"


def logs(profile: str, app: str, lines: int = 60) -> str:
    done = subprocess.run(
        [
            "databricks",
            "--profile",
            profile,
            "apps",
            "logs",
            app,
            "--tail-lines",
            str(lines),
        ],
        capture_output=True,
        text=True,
    )
    return done.stdout + done.stderr


def run_job(profile: str, names: HostNames, steps: list[dict[str, object]]) -> int:
    """One serverless run as the operator (the Lakebase endpoint resolves only in the workspace)."""
    base = remote(profile, names)
    endpoint = json.loads(
        databricks(profile, "postgres", "get-endpoint", names.endpoint)
    )
    task = {
        "scope": names.scope,
        "host": endpoint["status"]["hosts"]["host"],
        "database": "databricks_postgres",
        "endpoint": names.endpoint,
        "user": workspace(profile)[0],
        "schema": SCHEMA,
        "components": COMPONENTS,
        "logins": [
            workspace(profile)[0],
            *(app_info(profile, a)["client_id"] for a in names.apps),
        ],
        "steps": steps,
    }
    with tempfile.TemporaryDirectory() as scratch:
        (Path(scratch) / "task.json").write_text(json.dumps(task))
        databricks(
            profile,
            "workspace",
            "import",
            f"{base}/job/task.json",
            "--file",
            str(Path(scratch) / "task.json"),
            "--format",
            "RAW",
            "--overwrite",
        )
    listing = json.loads(databricks(profile, "workspace", "list", f"{base}/wheels"))
    wheels = [i["path"] for i in listing if i["path"].endswith(".whl")]
    body = {
        "run_name": f"{names.folder}-{int(time.time())}",
        "tasks": [
            {
                "task_key": "ops",
                "environment_key": "ops",
                "spark_python_task": {
                    "python_file": f"{base}/job/host_job.py",
                    "parameters": [f"{base}/job/task.json"],
                },
            }
        ],
        "environments": [
            {
                "environment_key": "ops",
                "spec": {
                    "environment_version": "3",
                    "dependencies": [*wheels, "databricks-sdk>=0.81.0", "certifi"],
                },
            }
        ],
    }
    submitted = databricks(
        profile, "jobs", "submit", "--no-wait", "--json", json.dumps(body)
    )
    run_id = json.loads(submitted)["run_id"]
    deadline = time.monotonic() + RUN_SECONDS
    while True:
        run = json.loads(databricks(profile, "jobs", "get-run", str(run_id)))
        if run["state"].get("life_cycle_state") in {
            "TERMINATED",
            "SKIPPED",
            "INTERNAL_ERROR",
        }:
            break
        if time.monotonic() > deadline:
            databricks(profile, "jobs", "cancel-run", str(run_id), check=False)
            print(
                f"gave up waiting for run {run_id} after {RUN_SECONDS} s and cancelled it",
                file=sys.stderr,
            )
            return 1
        time.sleep(15)
    out = json.loads(
        databricks(
            profile,
            "jobs",
            "get-run-output",
            str(run["tasks"][0]["run_id"]),
            check=False,
        )
        or "{}"
    )
    print(out.get("logs") or out.get("error") or json.dumps(out)[:2000])
    print(out.get("error_trace", "")[:3000])
    return 0 if run["state"].get("result_state") == "SUCCESS" else 1


def call(
    profile: str,
    url: str,
    path: str,
    method: str = "GET",
    body: object | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, str]:
    token = json.loads(databricks(profile, "auth", "token"))["access_token"]
    request = urllib.request.Request(
        url.rstrip("/") + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, response.read(1_000_000).decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read(2000).decode()


def watch(profile: str, url: str, path: str, seconds: float) -> None:
    """Read an event stream and print when each line arrives, relative to the request."""
    token = json.loads(databricks(profile, "auth", "token"))["access_token"]
    parts = urlsplit(url)
    started = time.monotonic()
    conn = http.client.HTTPSConnection(parts.netloc, timeout=seconds + 60)
    conn.request(
        "GET",
        path,
        headers={"Authorization": f"Bearer {token}", "Accept": "text/event-stream"},
    )
    response = conn.getresponse()
    print(
        f"{time.monotonic() - started:7.1f}s status {response.status} {response.getheader('content-type')}",
        flush=True,
    )
    try:
        while True:
            line = response.readline()
            if not line:
                print(
                    f"{time.monotonic() - started:7.1f}s stream ended by the server",
                    flush=True,
                )
                return
            text = line.decode().rstrip()
            if text:
                print(f"{time.monotonic() - started:7.1f}s {text[:100]}", flush=True)
    except Exception as error:
        print(
            f"{time.monotonic() - started:7.1f}s {type(error).__name__}: {str(error)[:100]}",
            flush=True,
        )
