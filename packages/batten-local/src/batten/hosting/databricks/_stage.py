"""Stage an admitted release's worker and source into a private temporary directory."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres

from ._deployment import Deployment


@contextmanager
def stage(
    deployment: Deployment, database: HostedConnection | str
) -> Generator[tuple[HostedWorkerPostgres, Path], None, None]:
    hosted = (
        HostedConnection(database) if isinstance(database, str) and database else None
    )
    if isinstance(database, HostedConnection):
        hosted = database
    with TemporaryDirectory(prefix="batten-databricks-") as directory:
        root = Path(directory)
        worker = root / "worker.mjs"
        source = root / "application.umf.json"
        worker.write_bytes(deployment.worker)
        source.write_bytes(deployment.source)
        yield (
            HostedWorkerPostgres(
                worker,
                source,
                deployment.command,
                hosted,
                deployment.identities,
                ddl=deployment.ddl,
            ),
            root,
        )
