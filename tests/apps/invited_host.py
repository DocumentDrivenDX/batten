"""Serve the fabricated shared-requests application for the invitation browser scenario.

`python tests/apps/invited_host.py <data> <port>`: initializes a fresh application in `data`
with invitations allowed, lets Rowan invite to and decide every request, and prints the ready
line. Dana and Eli are fixture outside people."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from batten.hosting.local import LocalRuntime, LocalSettings
from shared_requests import SharedRequests, application, assets, grant


async def main(data: Path) -> None:
    hooks = SharedRequests()
    definition = application(hooks, assets(data.parent / "assets"))
    local = LocalRuntime(
        definition, LocalSettings(data, int(sys.argv[2]), 4, 60.0, 65536, 32, 3600.0)
    )
    await local.initialize()
    await local.open()
    try:
        server = local.tables.server.get_uri()
        hooks.server = lambda: server
        grant(server, "rowan", "*", "*")
        await local.serve()
    finally:
        await local.aclose()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
