from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from batten.hosting.local import LocalRuntime, LocalSettings
from shared_notebook import Hooks, application, grant


async def main(data: Path) -> None:
    hooks = Hooks()
    local = LocalRuntime(
        application(hooks, data.parent),
        LocalSettings(data, int(sys.argv[2]), 4, 60.0, 65536, 32, 3600.0),
    )
    await local.initialize(shared=True)
    await local.open()
    try:
        grant(local.tables.server.get_uri(), local.person_id("rowan") or "", "nb1")
        await local.serve()
    finally:
        await local.aclose()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
