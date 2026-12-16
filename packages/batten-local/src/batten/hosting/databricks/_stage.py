"""Stage an admitted release into a private temporary directory: its source, with the prepared
worker or the installed UMF tables that answer its operations."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from batten.contracts import Identity
from batten.postgres.messaging import StageTarget
from batten.tables.execution import TableExecution
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres

from ._deployment import Deployment


@contextmanager
def stage(
    deployment: Deployment,
    database: HostedConnection | str,
    people: Mapping[str, Mapping[str, Any]] | None = None,
) -> Generator[tuple[HostedWorkerPostgres, Path], None, None]:
    if deployment.command is None:
        raise ValueError("this deployment serves UMF tables and has no prepared worker")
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
        # Staged messages go to the outbox of the stores schema, in the release's own scope.
        messaging = (
            None
            if deployment.stores is None
            else StageTarget(deployment.stores.schema, deployment.artifact.id)
        )
        yield (
            HostedWorkerPostgres(
                worker,
                source,
                deployment.command,
                hosted,
                deployment.identities if people is None else people,
                messaging,
                ddl=deployment.ddl,
                entitlements=deployment.entitlements is not None,
            ),
            root,
        )


class ServedTables(TableExecution):
    """The release's table operations on the installed tables. Starting the host opens them,
    which refuses a model that is not the installed one and never migrates."""

    def __init__(self, deployment: Deployment, tables: HostedTables) -> None:
        super().__init__(tables.provider, deployment.operations)
        self._tables = tables

    async def prepare(self) -> None:
        await self._tables.open()

    async def aclose(self) -> None:
        await self._tables.aclose()


@contextmanager
def stage_tables(
    deployment: Deployment,
    database: HostedConnection,
    authority: Identity,
    material: bytes,
) -> Generator[tuple[ServedTables, Path], None, None]:
    """Each call opens one of `database`'s connections, within its limit, as the person."""
    with TemporaryDirectory(prefix="batten-databricks-") as directory:
        root = Path(directory)
        source = root / "application.umf.json"
        source.write_bytes(deployment.source)
        tables = HostedTables(database, source, authority, material)
        yield ServedTables(deployment, tables), root
