from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable
from pathlib import Path

from batten.hosting.local.artifacts import ArgumentParser
from batten.umf_postgres.local.hosted_worker import require_tls_dsn

from ._deployment import Deployment
from ._stage import stage


def receipts_prune_command(
    argv: list[str], admit: Callable[[Path, Path], Deployment]
) -> int:
    parser = ArgumentParser(prog="batten-databricks receipts-prune")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("deployment", type=Path)
    args = parser.parse_args(argv)
    try:
        dsn = require_tls_dsn(os.environ["BATTEN_PROVISION_DATABASE_URL"])
        with stage(admit(args.bundle, args.deployment), "") as (provider, _):
            print(asyncio.run(provider.prune(dsn)))
        return 0
    except (KeyError, OSError, ValueError) as error:
        print(f"receipts-prune refused: {error}", file=sys.stderr)
        return 2
