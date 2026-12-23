"""Stage an admitted release into a private temporary directory: its source, with the prepared
worker, the installed UMF tables or the application's own code that answers its operations."""

from __future__ import annotations

from collections.abc import Callable, Collection, Generator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import psycopg
from batten.capabilities import BatchTablesBindingConfig
from batten.contracts import (
    Actor,
    Execution,
    Identity,
    OperationCall,
    OperationOutcome,
)
from batten.entitlements import EntitlementSettings, EntitlementSource
from batten.postgres.messaging import StageTarget
from batten.tables import TablePort
from batten.tables.batch import parse_batch_tables
from batten.tables.execution import TableExecution
from batten.umf_postgres import Identify
from batten.umf_postgres.hosted import HostedConnection, unreachable
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.local.hosted_worker import HostedWorkerPostgres
from batten.umf_postgres.local.worker_entitlements import worker_entitlements
from batten.umf_postgres.signing import identity_signer

from ._deployment import Deployment
from ._group_names import without_reads
from ._invited import Doors, entitled_as

Build = Callable[[TablePort, Mapping[str, str]], Execution]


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
                without_reads(deployment.identities, deployment.group_names)
                if people is None
                else people,
                messaging,
                ddl=deployment.ddl,
                entitlements=deployment.entitlements is not None,
            ),
            root,
        )


@contextmanager
def starting() -> Generator[None, None, None]:
    """A start that PostgreSQL stops fails with a code: the server logs the error, and
    PostgreSQL's own text can name roles, tables and values."""
    try:
        yield
    except psycopg.OperationalError as error:
        raise unreachable(error) from None
    except psycopg.Error as error:
        raise ValueError(
            f"tables_start_refused (SQLSTATE {error.sqlstate or 'none'})"
        ) from None


class ServedTables(TableExecution):
    """The release's table operations on the installed tables. Starting the host opens them,
    which refuses a model that is not the installed one and never migrates."""

    def __init__(self, deployment: Deployment, tables: HostedTables) -> None:
        super().__init__(tables.provider, deployment.operations)
        self._tables = tables
        self.batch = tables.batch  # for the host to bind; see `batch_tables`

    async def prepare(self) -> None:
        with starting():
            await self._tables.open()

    async def aclose(self) -> None:
        await self._tables.aclose()


class ServedApplication:
    """The application's own code over the installed tables, built when the host starts: the
    people are read from the database. It gets what a local host gives it, the table port and
    the person behind each native role."""

    def __init__(
        self,
        tables: HostedTables,
        build: Build,
        entitled: EntitlementSettings | None = None,
    ) -> None:
        self._tables, self._build, self._entitled = tables, build, entitled
        self.batch = tables.batch  # for the host to bind; the code never gets it
        self._execution: Execution | None = None

    async def prepare(self) -> None:
        with starting():
            await self._tables.open()
            await self._check_rows()
            self._execution = self._build(self._tables.provider, self._tables.subjects)
            await self._execution.prepare()

    async def _check_rows(self) -> None:
        """Entitlement rows that cannot be read stop the start."""
        if self._entitled is None:
            return
        try:
            await self._tables.entitlement_rows(self._entitled.grants, (), ())
        except psycopg.errors.InsufficientPrivilege:
            raise ValueError(
                "the batch role may not read the entitlement rows: let `batch` select "
                "them in the model"
            ) from None
        except psycopg.errors.UndefinedTable:
            raise ValueError(
                f"the model has no record {self._entitled.grants} for entitlement rows"
            ) from None

    def entitlements(
        self, groups: Callable[[Actor], Collection[str] | None]
    ) -> EntitlementSource | None:
        """The declared entitlements, with their rows read as the application's batch role."""
        settings = self._entitled
        if settings is None:
            return None
        return EntitlementSource(
            settings,
            lambda subjects, ids: self._tables.entitlement_rows(
                settings.grants, subjects, ids
            ),
            groups,
        )

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if self._execution is None:
            raise RuntimeError("the application's execution is not prepared")
        return await self._execution.invoke(call)

    async def aclose(self) -> None:
        try:
            if self._execution is not None:
                await self._execution.aclose()
        finally:
            await self._tables.aclose()


def batch_tables(execution: object) -> BatchTablesBindingConfig | None:
    """The batch identity of the installed tables, for hooks. A prepared worker has none."""
    if isinstance(execution, ServedTables | ServedApplication):
        return BatchTablesBindingConfig(execution.batch)
    return None


def entitlement_source(
    deployment: Deployment,
    provider: Execution,
    doors: Doors,
) -> EntitlementSource | None:
    """What the host needs to check a declared `resource`: from the installed tables, or from
    the prepared worker's store, with the person's groups and the subject their rows name,
    the permanent id of somebody only an invitation admits (SD-034 5.4)."""
    groups = doors.groups
    if isinstance(provider, ServedApplication):
        found = provider.entitlements(groups)
    else:
        found = worker_entitlements(deployment.entitlements, provider, groups)
    return None if found is None else replace(found, person=entitled_as(doors))


def check_execution(deployment: Deployment, build: Build | None) -> None:
    """The release declares the operations and the operator's code answers them: both or
    neither."""
    if deployment.own_operations and build is None:
        raise ValueError(
            "the release declares its own operations; the operator must bind `execution`"
        )
    if build is not None and not deployment.own_operations:
        raise ValueError(
            "`execution` is bound but the release declares no operations of its own"
        )


@contextmanager
def stage_tables(
    deployment: Deployment,
    database: HostedConnection,
    authority: Identity,
    material: bytes,
    build: Build | None = None,
    *,
    people: bool = True,
    added: Callable[[dict[str, str]], None] | None = None,
    identity_key: str | None = None,
    identify: Identify | None = None,
) -> Generator[tuple[Execution, Path], None, None]:
    """Each call opens one of `database`'s connections, within its limit, as the person whom
    `authority` admits. Only the commands in the release's `batch_tables` run as the batch
    role, and only from a hook. With `people=False`, for a job, no person can be acted as.
    On a shared installation `identity_key` signs each call, for whom `identify` says."""
    declared = deployment.settings.get("batch_tables")
    batch = None if declared is None else parse_batch_tables(declared)
    with TemporaryDirectory(prefix="batten-databricks-") as directory:
        root = Path(directory)
        source = root / "application.umf.json"
        source.write_bytes(deployment.source)
        tables = HostedTables(
            database,
            source,
            authority,
            material,
            batch,
            entitlements=deployment.entitlements is not None,
            people=people,
            added=added,
            signer=None if identity_key is None else identity_signer(identity_key)[0],
            identify=identify,
        )
        if build is None:
            yield ServedTables(deployment, tables), root
        else:
            yield ServedApplication(tables, build, deployment.entitlements), root
