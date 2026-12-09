"""Runs inside a Databricks serverless job, as the operator, against Lakebase.

Argument: a JSON file (in the synced workspace folder) with `host`, `database`, `endpoint`,
`user`, `schema`, `components`, `logins` and `steps`. A step is `provision` (create or upgrade
the store schema and let `logins` run it) or `cli` with `argv` for
`batten-databricks permissions`. The ledger key comes from the secret scope. Output is the CLI's
own JSON lines, so the operator reads what the command printed."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(sys.argv[1]).parent
sys.path[:0] = [str(HERE / "local"), str(HERE / "stubs")]

from batten.hosting.databricks._permissions_cli import parser, run
from batten.hosting.databricks._stores import COMPONENTS, ledger_key
from batten.postgres import migrate
from batten.postgres.permissions import LedgerKeys
from databricks.sdk import WorkspaceClient
from psycopg.conninfo import make_conninfo


def aio(coroutine):
    """The job runtime already has a loop running, so run on a thread of our own."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def main() -> int:
    task = json.loads(Path(sys.argv[1]).read_text())
    client = WorkspaceClient()
    raw = client.secrets.get_secret(task["scope"], "ledger-hmac").value
    keys = LedgerKeys(ledger_key(base64.b64decode(raw).decode()))

    def token() -> str:
        return client.postgres.generate_database_credential(task["endpoint"]).token

    dsn = make_conninfo(
        host=task["host"], port=5432, dbname=task["database"], user=task["user"],
        sslmode="verify-full", sslrootcert="/etc/ssl/certs/ca-certificates.crt",
    )
    code = 0
    for step in task["steps"]:
        print(f"## {json.dumps(step)}", flush=True)
        if step["do"] == "provision":
            async def go() -> dict[str, int]:
                async def password() -> str:
                    return token()

                found = [COMPONENTS[name] for name in task["components"]]
                return await migrate(dsn, task["schema"], task["logins"], found, password=password)

            print(json.dumps(aio(go())), flush=True)
        else:
            args = parser().parse_args(["--schema", task["schema"], *step["argv"]])
            code = code or aio(run(args, make_conninfo(dsn, password=token()), keys))
    return code


if __name__ == "__main__":
    result = main()
    if result:  # the job runtime reports even SystemExit(0) as a failure
        raise SystemExit(result)
