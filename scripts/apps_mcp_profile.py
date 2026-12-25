"""Install the `databricks-apps-mcp` profile as an App that serves MCP does and run the host's
start check (ADR-027).

Builds Batten's five wheels and a fabricated application wheel, writes the profile's
hash-checked install file, installs it with pip into a fresh environment, and runs the start
check under `python -P` with every wheel declared by its hash. In that environment the
official MCP client then lists and calls a declared operation served by `batten.mcp`. The
environment is refused under the `databricks-apps` lock, which does not hold the MCP SDK.
Runs only on the lock's target, Linux x86_64 with Python 3.11.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

from apps_profile import APP, check, installed_app, refuse
from host_locks import LOCKS, MCP, OWN

PROFILE = "databricks-apps-mcp"
SERVE = """
import asyncio
import mcp_types as types
from batten.contracts import Actor, Operation, OperationOutcome
from batten.mcp import McpServer, parse_catalog
from mcp import Client

catalog = parse_catalog({
    "instructions": "Fabricated.",
    "tools": [{
        "operation": "ping",
        "description": "Answer.",
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    }],
})


async def permitted(actor, operation):
    return True


server = McpServer(
    catalog, (Operation("ping", False),), application="probe", name="probe",
    version="1", permitted=permitted,
)


async def invoke(ctx, call):
    return OperationOutcome("succeeded", call.key or "", {"pong": True})


async def main():
    client_info = types.Implementation(name="probe-client", version="1")
    sdk = server.sdk(lambda ctx: Actor("person", "session"), invoke)
    async with Client(sdk, client_info=client_info) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        result = await client.call_tool("ping", {})
        assert names == ["ping"] and not result.is_error, (names, result)


asyncio.run(main())
"""


def main() -> None:
    if (sys.platform, platform.machine(), sys.version_info[:2]) != (
        "linux",
        "x86_64",
        (3, 11),
    ):
        sys.exit("apps_mcp_profile: runs only on Linux x86_64 with Python 3.11")
    lock = json.loads((LOCKS / f"{PROFILE}.json").read_bytes())
    with tempfile.TemporaryDirectory() as work:
        env, built = installed_app(Path(work), lock, [*OWN.values(), *MCP.values()])
        app = next(path for path in built if path.name.startswith(APP[1] + "-"))
        passed = check(env, built, profile=PROFILE)
        if passed.returncode != 0:
            sys.exit(f"apps_mcp_profile: the start check refused\n{passed.stderr}")
        served = subprocess.run(
            [str(env.python), "-P", "-c", SERVE], capture_output=True, text=True
        )
        if served.returncode != 0:
            sys.exit(f"apps_mcp_profile: the MCP server did not serve\n{served.stderr}")
        refuse(
            "under the databricks-apps lock",
            check(env, [path for path in built if "batten_mcp" not in path.name]),
            "mcp 2.4.0 (locked absent)",
        )
        refuse(
            "without the application's declaration",
            check(env, [path for path in built if path != app], profile=PROFILE),
            "example-app 1.0 (locked absent)",
        )
    print(f"apps_mcp_profile: the {PROFILE} profile installs, starts and serves MCP")


if __name__ == "__main__":
    main()
