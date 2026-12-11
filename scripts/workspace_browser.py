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

The one download is the Chrome for Testing `chrome-headless-shell` build for Linux arm64 (below;
the serverless nodes are aarch64, so the x86-64 build died with `Exec format error`), taken to
this machine, checked against the size and MD5 the server states, hashed (that archive sha256
only verifies the upload; the job separately hashes the *extracted* binary, which is the digest
`pins.json` takes, and prints it as its own `INFO binary sha256` line), and uploaded to the
volume. With `--app` the App fetches the same URL itself, which also tests its outbound access to
that host.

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
# The Apps container is x86-64 (Ubuntu 22.04), not aarch64: it needs this build, not the one above.
APP_URL = (
    "https://storage.googleapis.com/chrome-for-testing-public/"
    f"{VERSION}/linux64/chrome-headless-shell-linux64.zip"
)
APP_SIZE = 131_910_365  # Content-Length, HEAD request on 2026-12-10
APP_MD5_B64 = "iCCQTYN1SLoP4Z/nYaAlpA=="  # x-goog-hash, same request
FILES = ROOT / "scripts/probes/browser_files.json"  # written by scripts/browser_debs.py
ENTRY = ROOT / "scripts/probes/browser_entry.py"
APP_PROBE = ROOT / "scripts/probes/browser_probe.py"
EXPECTED = (
    "archive sha256 matches",
    "chrome-headless-shell in the archive",
    "chrome-headless-shell --version",
    "no missing shared libraries",
    "starts in at least one mode",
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


def plan(names: Names, app: bool, job: bool = True) -> list[str]:
    rows = (
        []
        if not job
        else [
            f"DOWNLOAD  {URL}",
            f"          one file, {SIZE:,} bytes (124 MiB), md5 (base64) {MD5_B64}; to a new empty "
            "temporary directory on this machine, then uploaded and the local copy removed",
            f"schema    {CATALOG}.{names.schema} with volume scratch ({ARCHIVE}, sources, config)",
            f"folder    {names.folder} (entry script)",
            "one serverless job run: unzip, sha256, ldd, start with and without the sandbox, "
            "build the host binding, run the conformance catalogue against a loopback fixture",
        ]
    )
    if app:
        rows += app_plan(names)
    return rows + ["then: list and delete all of it and print what is left"]


def app_files() -> list[dict[str, Any]]:
    return list(json.loads(FILES.read_text())["files"])


def app_plan(names: Names) -> list[str]:
    """What the App itself downloads, and what it checks before using each file."""
    files = app_files()
    total = APP_SIZE + sum(f["size"] for f in files)
    rows = [
        f"app       {names.app} (x86-64 Ubuntu 22.04) downloads, from the workspace side:",
        f"  zip     {APP_URL}",
        f"          {APP_SIZE:,} bytes, md5 (base64) {APP_MD5_B64}; the App refuses it unless "
        "size and md5 match, and reports the sha256 it saw",
    ]
    for f in files:
        rows += [
            f"  deb     {f['filename']}  {f['size']:,} bytes",
            f"          {f['url']}",
            f"          sha256 {f['sha256']}",
        ]
    rows.append(
        f"  total   {len(files) + 1} files, {total:,} bytes ({total / 2**20:.1f} MiB); each "
        "deb is refused unless size and sha256 match, then unpacked with `dpkg-deb -x` into a "
        "private directory (nothing is installed) and its directories become LD_LIBRARY_PATH"
    )
    return rows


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
    terminal = False
    try:
        for _ in range(180):
            state = json.loads(databricks(profile, "jobs", "get-run", str(run)))
            if state["state"]["life_cycle_state"] in {
                "TERMINATED",
                "INTERNAL_ERROR",
                "SKIPPED",
            }:
                terminal = True
                break
            time.sleep(10)
    finally:
        # Covers the real timeout, Ctrl-C and a polling error alike: never leave the run going.
        if not terminal:
            databricks(profile, "jobs", "cancel-run", str(run), check=False)
    tasks = state.get("tasks") or []
    task = tasks[0]["run_id"] if tasks else run
    out = json.loads(
        databricks(profile, "jobs", "get-run-output", str(task), check=False) or "{}"
    )
    logs = databricks(profile, "fs", "cat", f"dbfs:{names.volume}/out.txt", check=False)
    if not logs:  # the entry wrote nothing: show what the job reported
        logs = str(out.get("error", "")) + "\n" + str(out.get("logs", ""))[:1500]
        logs += "\n" + str(out.get("error_trace", ""))[:2500]
    return logs, str(state.get("state", {}).get("result_state"))


def run_app(profile: str, names: Names) -> tuple[str, list[str]]:
    """The existing App probe, fetching the same archive itself. It deletes its own app.
    Returns its combined output and the problems found in its report (never judged before)."""
    done = subprocess.run(
        [
            sys.executable,
            str(APP_PROBE),
            "--app-name",
            check_name(names.app),
            "--fetch-url",
            APP_URL,
            "--zip-md5",
            APP_MD5_B64,
            "--zip-size",
            str(APP_SIZE),
            "--files",
            json.dumps([
                {k: f[k] for k in ("filename", "url", "size", "sha256")}
                for f in app_files()
            ]),
            "--egress-host",
            "storage.googleapis.com,archive.ubuntu.com",
            *[
                arg
                for dependency in DEPENDENCIES
                for arg in ("--requirement", dependency)
            ],
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    output = done.stdout + done.stderr[-1500:]
    problems: list[str] = []
    if done.returncode:
        problems.append(
            f"browser_probe.py exited {done.returncode}: {done.stderr[-300:]}"
        )
        return output, problems
    try:
        report, _ = json.JSONDecoder().raw_decode(done.stdout)
    except (ValueError, IndexError) as error:
        problems.append(f"browser_probe.py printed no parseable report: {error}")
        return output, problems
    if report.get("state") != "done":
        problems.append(
            f"app probe state: {report.get('state')} ({report.get('error')})"
        )
        return output, problems
    with_sandbox = bool(report.get("with_sandbox", {}).get("started"))
    without_sandbox = bool(report.get("without_sandbox", {}).get("started"))
    if not (with_sandbox or without_sandbox):
        problems.append("app probe: neither sandbox mode started")
    ran = report.get("provider", {})
    if not ran.get("asked"):
        problems.append("app probe: the provider was not run")
    else:
        rows = str(ran.get("stdout", "")).splitlines()
        problems += [r for r in rows if r.startswith("RESULT FAIL")]
        for name in (
            "binary matches pins.json",
            "host binding built",
            "conformance catalogue qualified",
        ):
            if not any(r.startswith("RESULT ok") and name in r for r in rows):
                problems.append(f"app provider: never passed: {name}")
    if report.get("missing_libraries"):
        problems.append(
            f"app probe: missing shared libraries {report['missing_libraries']}"
        )
    return output, problems


def cleanup(profile: str, names: Names) -> list[str]:
    full = f"{CATALOG}.{names.schema}"
    if names.schema.startswith("batten_test_browser_"):
        databricks(profile, "volumes", "delete", f"{full}.scratch", check=False)
        databricks(profile, "schemas", "delete", full, "--force", check=False)
    try:
        entry = names.folder.format(user=user_name(profile))
        databricks(profile, "workspace", "delete", entry, "--recursive", check=False)
    except RuntimeError:
        pass  # the OAuth session may have expired over a long run; other deletes still ran
    databricks(profile, "apps", "delete", check_name(names.app), check=False)
    left: list[str] = names.all()
    verified = False
    for _ in range(12):  # deletion is asynchronous
        schemas = databricks(profile, "schemas", "list", CATALOG, check=False)
        apps = databricks(profile, "apps", "list", check=False)
        if not schemas and not apps:
            time.sleep(10)
            continue
        verified = True
        listing = " ".join([schemas, apps])
        left = [name for name in names.all() if name in listing]
        if not left:
            break
        time.sleep(10)
    if not verified:
        return [f"{name} (unverified: could not list)" for name in names.all()]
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
        "--app-only",
        action="store_true",
        help="the App only (implies --app): no job, no arm64 download, no schema or volume",
    )
    parser.add_argument(
        "--arch", action="store_true", help="job without the browser: facts only"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--run", action="store_true")
    args = parser.parse_args()
    profile = check_profile(args.profile)
    names = Names(secrets.token_hex(3))
    args.app = args.app or args.app_only
    print("\n".join(plan(names, args.app, not args.app_only)))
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
        if args.app_only:
            output, problems = run_app(profile, names)
            print(output)
        else:
            problems = run_everything(profile, names, args)
    finally:
        left = cleanup(profile, names)
        print("left behind:", ", ".join(left) if left else "nothing")
    print("\n".join(problems))
    print("PASS" if not problems else "FAIL")
    return 1 if problems else 0


def run_everything(profile: str, names: Names, args: argparse.Namespace) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="batten-browser-dl-") as folder:
        digest = ""
        if not args.arch:
            _, digest = download(Path(folder))
            print(f"downloaded archive sha256 {digest} (not the pins.json value)")
        entry = upload(profile, names, Path(folder), digest)
    logs, result = run_job(profile, names, entry)
    print(logs)
    problems = judge(logs, result)
    if args.app:
        output, app_problems = run_app(profile, names)
        print(output)
        problems += app_problems
    return problems


if __name__ == "__main__":
    raise SystemExit(main())
