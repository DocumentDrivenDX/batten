"""Install the approval tables as the provisioning identity, then report the runtime login."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg

OPERATOR = Path("/srv/operator")
APP = Path("/srv/app")
WORK = Path("/tmp/provision")


def run(*argv: str) -> dict[str, str]:
    done = subprocess.run(
        ["/opt/operator/bin/python", "-P", "-m", "batten.hosting.databricks", *argv],
        capture_output=True,
        text=True,
        cwd=WORK,
    )
    if done.returncode != 0:
        sys.exit(f"provision: {argv[0]} failed\n{done.stdout}{done.stderr}")
    lines = done.stdout.splitlines()
    return json.loads(lines[-1]) if lines else {}


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    login = os.environ.get("BATTEN_RUNTIME_ROLE", "batten_app_login")
    release = [str(APP / "app.bab"), str(APP / "deployment")]
    migration, binding = WORK / "migration.json", WORK / "binding.json"
    for stale in (migration, binding):
        stale.unlink(missing_ok=True)
    pins = run(
        "tables-prepare",
        *release,
        f"--configuration={OPERATOR / 'configuration.json'}",
        f"--prepared-migration={migration}",
        f"--binding={binding}",
    )
    people = OPERATOR / "roles.json"
    installed = run(
        "tables-migrate",
        *release,
        f"--login={login}",
        "--install",
        f"--config={people}",
        f"--config-sha256={hashlib.sha256(people.read_bytes()).hexdigest()}",
        f"--prepared-migration={migration}",
        f"--binding={binding}",
        *(f"--{key}={value}" for key, value in pins.items()),
    )
    run("tables-migrate", *release, f"--login={login}", "--grant-batch")
    with psycopg.connect(os.environ["BATTEN_PROVISION_DATABASE_URL"]) as db:
        row = db.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls "
            "FROM pg_roles WHERE rolname = %s",
            (login,),
        ).fetchone()
        major = db.execute("SHOW server_version_num").fetchone()
    flags = dict(zip(("super", "createrole", "createdb", "bypassrls"), row or ()))
    print(
        json.dumps({
            "installed": installed,
            "runtime_login": login,
            "runtime_flags": flags,
            "server_version_num": major[0] if major else None,
        })
    )


if __name__ == "__main__":
    main()
