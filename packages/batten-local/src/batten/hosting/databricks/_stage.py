from __future__ import annotations

import json
from collections.abc import Callable, Collection, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import psycopg
from batten.capabilities import BatchTablesBindingConfig
from batten.contracts import (
    Actor,
    Execution,
    Identity,
    InstalledPerson,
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
from batten.umf_postgres.local.app_engine import AppEngine
from batten.umf_postgres.local.app_entitlements import app_entitlements
from batten.umf_postgres.local.hosted_engine import HostedEnginePostgres, unbound
from batten.umf_postgres.signing import identity_signer

from ._deployment import Deployment
from ._documents import user_id
from ._group_names import without_reads
from ._invited import Doors

Engine = Callable[[Mapping[str, object]], AppEngine]
Build = Callable[[TablePort, Mapping[str, InstalledPerson]], Execution]


@contextmanager
def stage(
    deployment: Deployment,
    database: HostedConnection | str,
    people: Mapping[str, Mapping[str, Any]] | None = None,
    engine: Engine | None = unbound,
) -> Generator[tuple[HostedEnginePostgres, Path], None, None]:
    if deployment.command is None:
        raise ValueError(
            "this deployment serves UMF tables and has no prepared application"
        )
    if engine is None:
        raise ValueError(
            "the release is a prepared application; the operator must bind its `engine`"
        )
    hosted = (
        HostedConnection(database) if isinstance(database, str) and database else None
    )
    if isinstance(database, HostedConnection):
        hosted = database
    with TemporaryDirectory(prefix="batten-databricks-") as directory:
        root = Path(directory)
        messaging = (
            None
            if deployment.stores is None
            else StageTarget(deployment.stores.schema, deployment.artifact.id)
        )
        yield (
            HostedEnginePostgres(
                deployment.command,
                engine(json.loads(deployment.source)),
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
    try:
        yield
    except psycopg.OperationalError as error:
        raise unreachable(error) from None
    except psycopg.Error as error:
        raise ValueError(
            f"tables_start_refused (SQLSTATE {error.sqlstate or 'none'})"
        ) from None


class ServedTables(TableExecution):
    def __init__(self, deployment: Deployment, tables: HostedTables) -> None:
        super().__init__(tables.provider, deployment.operations)
        self._tables = tables
        self.batch = tables.batch

    async def prepare(self) -> None:
        with starting():
            await self._tables.open()

    async def installed_unchanged(self) -> bool:
        return await self._tables.installed_unchanged()

    async def aclose(self) -> None:
        await self._tables.aclose()


class ServedApplication:
    def __init__(
        self,
        tables: HostedTables,
        build: Build,
        entitled: EntitlementSettings | None = None,
        roster: Mapping[str, str] | None = None,
    ) -> None:
        self._tables, self._build, self._entitled = tables, build, entitled
        self._roster = {} if roster is None else roster
        self.batch = tables.batch
        self._execution: Execution | None = None

    async def installed_unchanged(self) -> bool:
        return await self._tables.installed_unchanged()

    async def prepare(self) -> None:
        with starting():
            await self._tables.open()
            await self._check_rows()
            self._execution = self._build(
                self._tables.provider, self._tables.installed(self._roster)
            )
            await self._execution.prepare()

    async def _check_rows(self) -> None:
        if self._entitled is None:
            return
        try:
            await self._tables.entitlement_rows(self._entitled.grants, (), ())
            await self._tables.refuse_malformed_persons(self._entitled.grants)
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
        self,
        groups: Callable[[Actor], Collection[str] | None],
        person: Callable[[Actor], str | None],
    ) -> EntitlementSource | None:
        settings = self._entitled
        if settings is None:
            return None
        return EntitlementSource(
            settings,
            lambda subjects, ids: self._tables.entitlement_rows(
                settings.grants, subjects, ids
            ),
            groups,
            person,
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
    if isinstance(execution, ServedTables | ServedApplication):
        return BatchTablesBindingConfig(execution.batch)
    return None


def entitlement_source(
    deployment: Deployment,
    provider: Execution,
    doors: Doors,
) -> EntitlementSource | None:
    groups = doors.groups
    if isinstance(provider, ServedApplication):
        return provider.entitlements(groups, doors.permanent_id)
    return app_entitlements(
        deployment.entitlements, provider, groups, doors.permanent_id
    )


def roster_ids(people: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    return {login: user_id(str(entry["id"])) for login, entry in people.items()}


def check_execution(
    deployment: Deployment, build: Build | None, engine: Engine | None
) -> None:
    if engine is not None and deployment.command is None:
        raise ValueError("`engine` is bound but the release serves UMF tables")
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
    roster: Mapping[str, str] | None = None,
) -> Generator[tuple[Execution, Path], None, None]:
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
            yield (
                ServedApplication(tables, build, deployment.entitlements, roster),
                root,
            )
