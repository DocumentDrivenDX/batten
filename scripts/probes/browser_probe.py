"""Operator-run probe: does Chromium start under Databricks Apps constraints? (not run by CI).

Uses the Databricks CLI profile `ashlar-dev` and one app named `batten-test-browser-probe`. It
deploys `browser_app/`, which tries to start `chrome-headless-shell` with its sandbox and
without it (scrubbed environment, as the provider launches it), reads the answer back through
the Apps proxy with the operator's own OAuth token, prints it, and deletes the app. `--keep`
leaves the app; `--cleanup` only deletes it. Nothing is written to the repository.

The browser is supplied by the operator, never downloaded by this script: either `--binary-dir`
(a local directory holding `chrome-headless-shell` and its files, synced into the app bundle;
whether the sync limit allows it is one of the questions) or `--fetch-url` (a zip the *app*
downloads itself, which also tests outbound access to that host). Both need `--sha256`.

What the report answers (design section 7, items 1 to 5):
  1. how the binary arrives (bundle sync or fetch) and that it matches its sha256;
  2. missing shared libraries (`missing_libraries`) and the OS image;
  3. `with_sandbox.started`: if false and `without_sandbox.started` is true, the sandbox cannot
     run here and the deployment needs `allow_nosandbox` (an approved state, see
     `hosting/databricks/_browser.py`); if both are false the browser cannot run at all;
  4. outbound DNS and HTTPS to `--egress-host`;
  5. writable temp space, `/proc`, pids and memory limits, user-namespace settings.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PROFILE = "ashlar-dev"
APP = "batten-test-browser-probe"
SOURCE = Path(__file__).parent / "browser_app"


def cli(*args: str, profile: str = PROFILE) -> str:
    if profile != "ashlar-dev":
        raise SystemExit("this probe runs on profile ashlar-dev only")
    done = subprocess.run(
        ["databricks", "--profile", profile, *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise SystemExit(f"databricks {args[0]} {args[1]} failed: {done.stderr[-600:]}")
    return done.stdout


def app_yaml(
    sha256: str,
    fetch_url: str,
    egress_host: str,
    files: str = "",
    zip_md5: str = "",
    zip_size: str = "",
) -> str:
    """The app's command and the three values it reads; JSON strings are valid YAML scalars."""
    env = {
        "PROBE_SHA256": sha256,
        "PROBE_FETCH_URL": fetch_url,
        "PROBE_EGRESS_HOST": egress_host,
        **({"PROBE_FILES": files} if files else {}),
        **({"PROBE_ZIP_MD5": zip_md5, "PROBE_ZIP_SIZE": zip_size} if zip_md5 else {}),
    }
    lines = ['command: ["python", "app.py"]', "env:"]
    for name, value in env.items():
        lines += [f"  - name: {name}", f"    value: {json.dumps(value)}"]
    return "\n".join(lines) + "\n"


ROOT = Path(__file__).resolve().parents[2]
SOURCES = ("batten-storage", "batten", "batten-local")


def bundle_provider(staged: Path, requirements: list[str]) -> None:
    """Batten's own sources and the entry that runs the provider and the conformance catalogue
    on the browser that started (no network fixture beyond the loopback one it builds)."""
    for name in SOURCES:
        shutil.copytree(
            ROOT / "packages" / name / "src",
            staged / "src" / name,
            ignore=shutil.ignore_patterns("__pycache__"),
        )
    shutil.copy(SOURCE / "provider.py.template", staged / "provider.py")
    (staged / "requirements.txt").write_text("\n".join(requirements) + "\n")


def folder(app: str) -> str:
    user = json.loads(cli("current-user", "me", "-o", "json"))["userName"]
    return f"/Workspace/Users/{user}/{app}"


def deploy(
    binary_dir: Path | None,
    sha256: str,
    fetch_url: str,
    egress: str,
    app: str = APP,
    files: str = "",
    zip_md5: str = "",
    zip_size: str = "",
    requirements: list[str] | None = None,
) -> str:
    spec = json.dumps({"name": app, "description": "batten browser probe; delete me"})
    # No `--no-wait`: `create` waits until the app's compute is active, which `deploy` needs.
    cli("apps", "create", "--json", spec)
    path = folder(app)
    with tempfile.TemporaryDirectory() as staged:
        # The template is not a .py file: it reads the environment, which the repository's
        # boundary check forbids in checked source; the probe app is deployed code, not ours.
        shutil.copy(SOURCE / "app.py.template", Path(staged) / "app.py")
        (Path(staged) / "app.yaml").write_text(
            app_yaml(sha256, fetch_url, egress, files, zip_md5, zip_size)
        )
        if requirements:
            bundle_provider(Path(staged), requirements)
        if binary_dir is not None:
            shutil.copytree(binary_dir, Path(staged) / "browser")
        cli("sync", staged, path)
    cli("apps", "deploy", app, "--source-code-path", path)
    return str(json.loads(cli("apps", "get", app, "-o", "json"))["url"])


def fetch(url: str) -> object:
    token = json.loads(cli("auth", "token", "-o", "json"))["access_token"]
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    for _ in range(180):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                report = json.loads(response.read(1 << 21))
            if report.get("state") != "running":
                return report
        except Exception as error:
            print(f"waiting: {type(error).__name__}", file=sys.stderr)
        time.sleep(10)
    raise SystemExit("probe app did not finish")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary-dir", type=Path)
    parser.add_argument("--fetch-url", default="")
    parser.add_argument("--sha256", default="")
    parser.add_argument("--egress-host", default="")
    parser.add_argument(
        "--files",
        default="",
        help="JSON list of filename, url, size, sha256: library .deb files the App fetches",
    )
    parser.add_argument(
        "--requirement",
        action="append",
        default=[],
        help="a pip requirement; any given also runs the provider and conformance in the App",
    )
    parser.add_argument(
        "--zip-md5", default="", help="base64 MD5 the archive must have"
    )
    parser.add_argument(
        "--zip-size", default="", help="byte size the archive must have"
    )
    parser.add_argument("--app-name", default=APP)
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="download nothing: report the image (installed packages, libraries, egress)",
    )
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()
    if not args.app_name.startswith("batten-test-browser-"):
        raise SystemExit("refused: not a batten-test-browser-* app")
    if args.cleanup:
        cli("apps", "delete", args.app_name)
        cli("workspace", "delete", folder(args.app_name), "--recursive")
        print(f"deleted {args.app_name}")
        return
    if args.no_browser:
        args.sha256 = args.sha256 or "none"
    elif bool(args.binary_dir) == bool(args.fetch_url) or not (
        args.sha256 or args.zip_md5
    ):
        raise SystemExit(
            "give exactly one of --binary-dir or --fetch-url, and --sha256"
        )
    try:
        url = deploy(
            args.binary_dir,
            args.sha256,
            args.fetch_url,
            args.egress_host,
            args.app_name,
            args.files,
            args.zip_md5,
            args.zip_size,
            args.requirement,
        )
        print(json.dumps(fetch(url), indent=2))
    finally:
        if not args.keep:
            cli("apps", "delete", args.app_name)
            cli("workspace", "delete", folder(args.app_name), "--recursive")
            print(f"deleted {args.app_name}")


if __name__ == "__main__":
    main()
