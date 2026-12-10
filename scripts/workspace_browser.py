"""Operator-run probe of Batten's headless browser on the Databricks dev workspace.

Accepts only the CLI profile `ashlar-dev`. Creates only resources named `batten-test-browser-<id>`
(a schema with one volume that holds the browser archive and the Batten sources, a workspace
folder for the entry script, one serverless job run, and with `--app` one App), then lists and
deletes everything it made, including after a failure. Nothing it produces is committed and no
credential is written anywhere; the job and the App mint nothing and read no secret.

    export PYTHONPATH=scripts
    uv run python scripts/workspace_browser.py --dry-run          # the plan and every download; no calls
    uv run python scripts/workspace_browser.py --run              # serverless job only
    uv run python scripts/workspace_browser.py --run --app        # also the Apps container

The one download is the Chrome for Testing `chrome-headless-shell` build for Linux arm64 (below; the serverless
nodes are aarch64, so the x86-64 build died with `Exec format error`), taken
to this machine, checked against the size and MD5 the server states, hashed (the SHA-256 is what
`pins.json` takes, because the source publishes none), and uploaded to the volume. With `--app`
the App fetches the same URL itself, which also tests its outbound access to that host.

The job (`probes/browser_entry.py`) prints `RESULT ok|FAIL <name>` lines, and this script exits 1
if one fails or is missing, so claims in docs/services.json that name this script are asserted
here. `INFO` lines (kernel, user namespaces, limits, outcomes per conformance case) are observed,
not judged: say so when recording them."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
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
VERSION = "159.0.8154.59"
URL = (
    "https://storage.googleapis.com/chrome-for-testing-public/"
    f"{VERSION}/linux-arm64/chrome-headless-shell-linux-arm64.zip"
)
ARCHIVE = "chrome-headless-shell-linux-arm64.zip"
SIZE = 130_026_028  # Content-Length, read with a HEAD request on 2026-12-10
MD5_B64 = "i+s9hS3yylK1qwOgMXlAMg=="  # x-goog-hash, same request
ENTRY = ROOT / "scripts/probes/browser_entry.py"
APP_PROBE = ROOT / "scripts/probes/browser_probe.py"
EXPECTED = (
    "archive sha256 matches",
    "chrome-headless-shell in the archive",
    "chrome-headless-shell --version",
    "no missing shared libraries",
    "starts with its sandbox",
    "starts without its sandbox",
    "host binding built",
    "conformance catalogue qualified",
)
DEPENDENCIES = [
    "psycopg[binary]",
    "psycopg-pool",
    "databricks-sdk>=0.81.0",
    "starlette>=1.10,<2",
    "uvicorn>=0.54,<1",
    "opentelemetry-sdk>=1.45,<2",
]


class Names:
    def __init__(self, token: str) -> None:
        self.token = token
        self.schema = f"batten_test_browser_{token}"
        self.volume = f"/Volumes/{CATALOG}/{self.schema}/scratch"
        self.folder = f"/Workspace/Users/{{user}}/{PREFIX}browser-{token}"
        self.app = f"{PREFIX}browser-{token}"

    def all(self) -> list[str]:
        return [self.schema, self.app]


def plan(names: Names, app: bool) -> list[str]:
    rows = [
        f"DOWNLOAD  {URL}",
        f"          one file, {SIZE:,} bytes (124 MiB), md5 (base64) {MD5_B64}; to a new empty "
        "temporary directory on this machine, then uploaded and the local copy removed",
        f"schema    {CATALOG}.{names.schema} with volume scratch ({ARCHIVE}, sources, config)",
        f"folder    {names.folder} (entry script)",
        "one serverless job run: unzip, sha256, ldd, start with and without the sandbox, "
        "build the host binding, run the conformance catalogue against a loopback fixture",
    ]
    if app:
        rows.append(
            f"app       {names.app}: downloads the same URL itself ({SIZE:,} bytes from the "
            "workspace side), starts it in the Apps container with and without the sandbox"
        )
    return rows + ["then: list and delete all of it and print what is left"]


def download(folder: Path) -> tuple[Path, str]:
    """One GET, size and MD5 checked against what the server stated. Returns the file and its
    SHA-256."""
    target = folder / ARCHIVE
    md5, sha = hashlib.md5(), hashlib.sha256()  # md5 only checks the transfer
    with urllib.request.urlopen(URL, timeout=120) as response, target.open("wb") as out:
        while block := response.read(1 << 20):
            out.write(block)
            md5.update(block)
            sha.update(block)
    if target.stat().st_size != SIZE:
        raise RuntimeError(f"size {target.stat().st_size} is not {SIZE}")
    if base64.b64encode(md5.digest()).decode() != MD5_B64:
        raise RuntimeError("the download does not match the stated MD5")
    return target, sha.hexdigest()


def upload(profile: str, names: Names, folder: Path, digest: str) -> str:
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
    (folder / "config.json").write_text(
        json.dumps({"archive": ARCHIVE if digest else "", "archive_sha256": digest})
    )
    databricks(profile, "schemas", "create", names.schema, CATALOG)
    databricks(
        profile, "volumes", "create", CATALOG, names.schema, "scratch", "MANAGED"
    )
    for source in ("sources.tar.gz", "config.json", *([ARCHIVE] if digest else [])):
        databricks(
            profile,
            "fs",
            "cp",
            str(folder / source),
            f"dbfs:{names.volume}/{source}",
            "--overwrite",
        )
    entry = names.folder.format(user=user_name(profile))
    databricks(profile, "workspace", "mkdirs", entry)
    databricks(
        profile,
        "workspace",
        "import",
        f"{entry}/browser_entry.py",
        "--file",
        str(ENTRY),
        "--format",
        "RAW",
        "--language",
        "PYTHON",
        "--overwrite",
    )
    return f"{entry}/browser_entry.py"


def run_job(profile: str, names: Names, entry: str) -> tuple[str, str]:
    body = {
        "run_name": f"{PREFIX}browser-{names.token}",
        "tasks": [
            {
                "task_key": "probe",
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
    for _ in range(180):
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
    logs = databricks(profile, "fs", "cat", f"dbfs:{names.volume}/out.txt", check=False)
    if not logs:  # the entry wrote nothing: show what the job reported
        logs = str(out.get("error", "")) + "\n" + str(out.get("logs", ""))[:1500]
        logs += "\n" + str(out.get("error_trace", ""))[:2500]
    return logs, str(state.get("state", {}).get("result_state"))


def run_app(profile: str, names: Names, digest: str) -> str:
    """The existing App probe, fetching the same archive itself. It deletes its own app."""
    done = subprocess.run(
        [
            sys.executable,
            str(APP_PROBE),
            "--app-name",
            check_name(names.app),
            "--fetch-url",
            URL,
            "--sha256",
            digest,
            "--egress-host",
            "storage.googleapis.com",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout + done.stderr[-1500:]


def cleanup(profile: str, names: Names) -> list[str]:
    full = f"{CATALOG}.{names.schema}"
    databricks(profile, "volumes", "delete", f"{full}.scratch", check=False)
    databricks(profile, "schemas", "delete", full, "--force", check=False)
    entry = names.folder.format(user=user_name(profile))
    databricks(profile, "workspace", "delete", entry, "--recursive", check=False)
    databricks(profile, "apps", "delete", check_name(names.app), check=False)
    left: list[str] = names.all()
    for _ in range(12):  # deletion is asynchronous
        listing = " ".join([
            databricks(profile, "schemas", "list", CATALOG, check=False),
            databricks(profile, "apps", "list", check=False),
        ])
        left = [name for name in names.all() if name in listing]
        if not left:
            break
        time.sleep(10)
    return left


def judge(logs: str, result: str) -> list[str]:
    """A RESULT line that is not ok, an expected check that never ran, or a job that did not
    succeed. The checks are asserted by the entry script; this only counts them."""
    rows = [line for line in logs.splitlines() if line.startswith("RESULT ")]
    bad = [line for line in rows if not line.startswith("RESULT ok")]
    missing = [
        f"never ran: {name}"
        for name in EXPECTED
        if not any(f" {name}" in line for line in rows)
    ]
    return bad + missing + ([] if result == "SUCCESS" else [f"job result {result}"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=PROFILE)
    parser.add_argument("--app", action="store_true")
    parser.add_argument(
        "--arch", action="store_true", help="job without the browser: facts only"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--run", action="store_true")
    args = parser.parse_args()
    profile = check_profile(args.profile)
    names = Names(secrets.token_hex(3))
    print("\n".join(plan(names, args.app)))
    if args.dry_run:
        return 0
    describe = subprocess.run(
        ["databricks", "auth", "describe", "--profile", profile],
        capture_output=True,
        text=True,
        check=False,
    )
    if describe.returncode or "profile: ashlar-dev" not in describe.stdout:
        print("the ashlar-dev login is not usable; log in yourself and run again")
        return 2
    problems: list[str] = ["the run did not finish"]
    try:
        with tempfile.TemporaryDirectory(prefix="batten-browser-dl-") as folder:
            if args.arch:
                digest = ""
            else:
                archive, digest = download(Path(folder))
                print(f"archive sha256 {digest}")
            entry = upload(profile, names, Path(folder), digest)
        logs, result = run_job(profile, names, entry)
        print(logs)
        problems = judge(logs, result)
        if args.app:
            print(run_app(profile, names, digest))
    finally:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
    print("\n".join(problems))
    print("PASS" if not problems else "FAIL")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
