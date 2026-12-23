"""Serve the fabricated notebook on a shared table installation for the browser scenario.

`python tests/apps/shared_host.py <data> <port>`: initializes a fresh shared data directory,
lets Rowan invite to notebook `nb1`, and prints the ready line. Dana and Eli are fixture
outside people; Rowan and Sasha are development identities."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from batten.hosting.local import LocalRuntime, LocalSettings
from shared_notebook import Hooks, application, grant, permanent_of


async def main(data: Path) -> None:
    hooks = Hooks()
    local = LocalRuntime(
        application(hooks, data.parent),
        LocalSettings(data, int(sys.argv[2]), 4, 60.0, 65536, 32, 3600.0),
    )
    await local.initialize(shared=True)
    await local.open()
    try:
        hooks.permanent = permanent_of(local)
        grant(local.tables.server.get_uri(), "rowan", "nb1")
        await local.serve()
    finally:
        await local.aclose()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
