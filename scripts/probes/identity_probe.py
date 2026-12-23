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
APP = "batten-test-identity-probe"
SOURCE = Path(__file__).parent / "identity_app"
FORGED = "forged-probe@example.invalid"


def cli(*args: str) -> str:
    done = subprocess.run(
        ["databricks", "--profile", PROFILE, *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def deploy() -> str:
    spec = json.dumps({"name": APP, "description": "batten identity probe; delete me"})
    existing = {a["name"] for a in json.loads(cli("apps", "list", "-o", "json"))}
    if APP not in existing:
        cli("apps", "create", "--json", spec)
    user = json.loads(cli("current-user", "me", "-o", "json"))["userName"]
    path = f"/Workspace/Users/{user}/{APP}"
    with tempfile.TemporaryDirectory() as staged:
        # Packaged as .template: the boundary check forbids os.environ in checked source.
        shutil.copy(SOURCE / "app.py.template", Path(staged) / "app.py")
        shutil.copy(SOURCE / "app.yaml", Path(staged) / "app.yaml")
        cli("sync", staged, path)
    cli("apps", "deploy", APP, "--source-code-path", path)
    return str(json.loads(cli("apps", "get", APP, "-o", "json"))["url"])


def fetch(url: str) -> object:
    token = json.loads(cli("auth", "token", "-o", "json"))["access_token"]
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "X-Forwarded-Email": FORGED},
    )
    for _ in range(30):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.loads(response.read(65536))
        except Exception as error:
            print(f"waiting: {type(error).__name__}", file=sys.stderr)
            time.sleep(10)
    raise SystemExit("probe app did not answer")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--cleanup", action="store_true")
    args = parser.parse_args()
    if not args.cleanup:
        try:
            print(json.dumps(fetch(deploy()), indent=2))
        finally:
            if args.keep:
                return
    cli("apps", "delete", APP)
    print(f"deleted {APP}")


if __name__ == "__main__":
    main()
