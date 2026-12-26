"""Workspace probe for network egress on a Databricks app (not run by `check.py` or CI).

It settles the question the address policy depends on: from inside a deployed Databricks app,
do public names resolve to public addresses, and can the app open a TLS connection to one of
them on port 443? If the Apps runtime routes egress through a proxy that changes resolution
(answers that look private), the address policy would refuse every request and egress would
need a proxy mode (CONTRACT-029, workspace policy note).

It deploys a tiny stdlib-only app named `batten-test-egress-probe`, asks it to resolve and
connect to public hosts, prints a classification, and always deletes the app. It changes no network policy (that is account-level and not allowed here) and touches only
the CLI profile `ashlar-dev` and sends nothing but a public hostname lookup and a TLS
handshake. Nothing is written to the repository.

Run it by hand, with the Databricks CLI installed and logged in to that profile:

    uv run python scripts/probe_databricks_egress.py --profile ashlar-dev --workspace-dir /Workspace/Users/<you>/batten-test-egress-probe

The command names and the app's environment (`DATABRICKS_APP_PORT`, the bearer-token
call to the app URL) are written from memory of the CLI and have not been run."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

PROFILE = "ashlar-dev"
APP = "batten-test-egress-probe"
HOSTS = ("example.com", "www.python.org")

APP_SOURCE = """
import ipaddress, json, os, socket, ssl
from http.server import BaseHTTPRequestHandler, HTTPServer

HOSTS = %(hosts)r


def probe(host):
    out = {"host": host}
    try:
        found = sorted({i[4][0] for i in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)})
    except OSError as error:
        return {**out, "resolve": "failed", "error": type(error).__name__}
    out["answers"] = found
    out["all_global"] = all(ipaddress.ip_address(a).is_global for a in found)
    try:
        with socket.create_connection((found[0], 443), 5) as raw:
            context = ssl.create_default_context()
            with context.wrap_socket(raw, server_hostname=host) as tls:
                out["tls"] = tls.version()
    except OSError as error:
        out["tls"] = "failed: " + type(error).__name__
    out["proxy_env"] = sorted(k for k in os.environ if k.lower().endswith("_proxy"))
    return out


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps([probe(h) for h in HOSTS]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return None


HTTPServer(("0.0.0.0", int(os.environ.get("DATABRICKS_APP_PORT", "8000"))), Handler).serve_forever()
"""


def cli(*args: str, profile: str) -> str:
    done = subprocess.run(
        ["databricks", *args, "--profile", profile],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout


def outbound_network(profile: str, warehouse: str) -> str:
    """The workspace's own record of denied or logged outbound attempts. The table may be
    absent or unreadable for this principal; the failure is printed, not hidden."""
    body = {
        "warehouse_id": warehouse,
        "wait_timeout": "30s",
        "statement": "SELECT * FROM system.access.outbound_network ORDER BY 1 DESC LIMIT 20",
    }
    try:
        return cli(
            "api",
            "post",
            "/api/2.0/sql/statements",
            "--json",
            json.dumps(body),
            profile=profile,
        )
    except subprocess.CalledProcessError as error:
        return f"outbound_network not readable: {error.stderr.strip()[:200]}"


def wait_for_url(profile: str) -> str:
    for _ in range(60):
        info = json.loads(cli("apps", "get", APP, "-o", "json", profile=profile))
        state = (info.get("app_status") or {}).get("state")
        if state == "RUNNING" and info.get("url"):
            return str(info["url"])
        time.sleep(10)
    raise SystemExit("the probe app did not reach RUNNING in ten minutes")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", default=PROFILE)
    parser.add_argument("--workspace-dir", required=True)
    parser.add_argument(
        "--warehouse-id",
        help="also read recent rows of system.access.outbound_network through this SQL warehouse",
    )
    args = parser.parse_args()
    if args.profile != PROFILE:
        raise SystemExit(f"this probe runs on the {PROFILE} profile only")
    if not args.workspace_dir.rstrip("/").endswith(APP):
        raise SystemExit(f"--workspace-dir must end with {APP}")
    profile = args.profile
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder)
        (source / "app.py").write_text(APP_SOURCE % {"hosts": HOSTS})
        (source / "app.yaml").write_text('command: ["python", "app.py"]\n')
        created = False
        try:
            cli("apps", "create", APP, profile=profile)
            created = True
            cli(
                "workspace",
                "import-dir",
                str(source),
                args.workspace_dir,
                "--overwrite",
                profile=profile,
            )
            cli(
                "apps",
                "deploy",
                APP,
                "--source-code-path",
                args.workspace_dir,
                profile=profile,
            )
            url = wait_for_url(profile)
            token = json.loads(cli("auth", "token", profile=profile))["access_token"]
            request = urllib.request.Request(url)
            request.add_unredirected_header("Authorization", f"Bearer {token}")
            with urllib.request.urlopen(request, timeout=60) as reply:
                report = json.load(reply)
            print(json.dumps(report, indent=2))
            usable = all(
                item.get("all_global") and item.get("tls", "").startswith("TLS")
                for item in report
            )
            print("address policy compatible:", usable)
            if args.warehouse_id:
                print(outbound_network(profile, args.warehouse_id))
            sys.exit(0 if usable else 1)
        finally:
            if created:
                cli("apps", "delete", APP, profile=profile)
                print(f"deleted app {APP}")
            cli(
                "workspace",
                "delete",
                args.workspace_dir,
                "--recursive",
                profile=profile,
            )


if __name__ == "__main__":
    main()
