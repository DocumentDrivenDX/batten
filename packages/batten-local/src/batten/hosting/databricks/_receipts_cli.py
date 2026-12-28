from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

from batten.hosting.local.artifacts import ArgumentParser

from ._deployment import Deployment
from ._installation import operator_session
from ._relational import provisioning_connection
from ._stage import stage


def receipts_prune_command(
    argv: list[str], admit: Callable[[Path, Path], Deployment]
) -> int:
    parser = ArgumentParser(prog="batten-databricks receipts-prune")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    args = parser.parse_args(argv)
    try:
        session = operator_session(
            args.bundle,
            args.deployment,
            admit,
            lambda admitted: provisioning_connection(admitted.data),
        )
        with stage(session.admitted, "") as (provider, _):
            print(asyncio.run(provider.prune(session.connection.fresh_dsn())))
        return 0
    except (KeyError, OSError, ValueError) as error:
        print(f"receipts-prune refused: {error}", file=sys.stderr)
        return 2
