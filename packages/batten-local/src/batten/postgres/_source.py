"""One pool of PostgreSQL connections for every store of a process."""

from __future__ import annotations

import asyncio
import logging
import random
import re
from collections.abc import Awaitable, Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

import psycopg
from batten.umf_postgres.hosted import (
    DatabaseUnreachable,
    connection_failure,
    unreachable,
)
from psycopg import AsyncConnection, AsyncCursor, errors, sql
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from ._model import (
    PLATFORM_TABLE,
    Component,
    StoreUnavailable,
    check_component,
    check_schema,
    migration_digest,
    raw,
    runtime_role,
)

T = TypeVar("T")
LOG = logging.getLogger("batten.postgres")
ATTEMPTS = 3
UNKNOWN = StoreUnavailable().code
RETRYABLE = (
    errors.SerializationFailure,
    errors.DeadlockDetected,
    errors.LockNotAvailable,
    psycopg.OperationalError,
)


@dataclass(frozen=True)
class SourceSettings:
    conninfo: str  # checked by require_tls_dsn on Databricks
    schema: str = "batten_store"
    min_size: int = 1
    max_size: int = 8  # per process, shared by every store
    acquire_timeout_s: float = 5.0
    statement_timeout_ms: int = 5_000
    lock_timeout_ms: int = 2_000
    max_lifetime_s: float = 2_700  # under the one-hour Lakebase token
    max_idle_s: float = 300

    def __post_init__(self) -> None:
        check_schema(self.schema)
        if not self.conninfo:
            raise ValueError("store conninfo required")
        if not 0 <= self.min_size <= self.max_size or self.max_size < 1:
            raise ValueError("store pool size")
        for value in (
            self.acquire_timeout_s,
            self.statement_timeout_ms,
            self.lock_timeout_ms,
            self.max_lifetime_s,
            self.max_idle_s,
        ):
            if value <= 0:
                raise ValueError("store timeouts must be positive")


Password = Callable[[], Awaitable[str]]


def _connection_class(
    password: Password | None, failed: Callable[[str], None]
) -> type[AsyncConnection[Any]]:
    """A connection class that asks `password` for a fresh credential on every new
    connection, so a short-lived token never outlives its pool entry. The pool logs the error
    of a connection it could not make, so that error is only the code given to `failed`."""

    class Fresh(AsyncConnection[Any]):
        @classmethod
        async def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:
            try:
                if password is not None:
                    kwargs["password"] = await password()
                made = await super().connect(conninfo, **kwargs)
            except Exception as error:
                code = connection_failure(error)
                failed(code)
                raise DatabaseUnreachable(code) from None
            failed(UNKNOWN)
            return made

    return Fresh


async def _check(connection: AsyncConnection[Any]) -> None:
    """The pool's own check, whose error it logs too."""
    try:
        await AsyncConnectionPool.check_connection(connection)
    except psycopg.Error as error:
        raise unreachable(error) from None


_SHARED: ContextVar[tuple[ConnectionSource, AsyncCursor[Any]] | None] = ContextVar(
    "batten.postgres.shared", default=None
)


class ConnectionSource:
    """Opened by `prepare`; every store transaction goes through `run`."""

    def __init__(
        self,
        settings: SourceSettings,
        password: Password | None = None,
        name: str = "batten.store",
    ) -> None:
        self.settings, self._password, self._name = settings, password, name
        self._pool: AsyncConnectionPool[Any] | None = None
        self._failure = UNKNOWN  # why the last connection was not made
        self._setup = raw(
            "SET LOCAL ROLE {}; SET LOCAL search_path = pg_catalog; "
            "SET LOCAL statement_timeout = {}; SET LOCAL lock_timeout = {}; "
            "SET LOCAL idle_in_transaction_session_timeout = {}"
        ).format(
            sql.Identifier(runtime_role(settings.schema)),
            sql.Literal(settings.statement_timeout_ms),
            sql.Literal(settings.lock_timeout_ms),
            sql.Literal(settings.statement_timeout_ms * 4),
        )

    async def _open(self) -> AsyncConnectionPool[Any]:
        if self._pool is None:
            s = self.settings
            pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
                s.conninfo,
                min_size=s.min_size,
                max_size=s.max_size,
                open=False,
                timeout=s.acquire_timeout_s,
                max_lifetime=s.max_lifetime_s,
                max_idle=s.max_idle_s,
                connection_class=_connection_class(self._password, self._failed),
                kwargs={
                    "prepare_threshold": None,
                    "autocommit": False,
                    "application_name": self._name,
                },
                check=_check,
                name=self._name,
            )
            try:
                await pool.open(wait=True, timeout=s.acquire_timeout_s)
            except PoolTimeout:
                await pool.close()
                raise StoreUnavailable(code=self._failure) from None
            self._pool = pool
        return self._pool

    def _failed(self, code: str) -> None:
        self._failure = code

    async def aclose(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.close()

    async def prepare(self, components: Sequence[Component]) -> None:
        """Refuse unless the database is ready for exactly this code; never migrates."""
        for component in components:
            check_component(component)
        pool = await self._open()
        schema = self.settings.schema
        try:
            async with pool.connection() as conn:
                if conn.info.server_version // 10000 != 18:
                    raise ValueError("store server must be PostgreSQL 18")
                await self._check_role(conn)
                async with conn.cursor() as cur:
                    await self._check_database(cur, schema, components)
        except (PoolTimeout, psycopg.OperationalError):
            raise StoreUnavailable(code=self._failure) from None

    async def _check_role(self, conn: AsyncConnection[Any]) -> None:
        try:
            async with conn.transaction():
                await conn.execute(
                    sql.SQL("SET LOCAL ROLE {}").format(
                        sql.Identifier(runtime_role(self.settings.schema))
                    )
                )
        except (errors.InsufficientPrivilege, errors.UndefinedObject):
            raise ValueError("store role membership missing") from None

    async def _check_database(
        self, cur: AsyncCursor[Any], schema: str, components: Sequence[Component]
    ) -> None:
        await cur.execute(
            sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(runtime_role(schema)))
        )
        await cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
        if await cur.fetchone() is None:
            raise ValueError("store schema missing")
        for component in components:
            for extension in component.extensions:
                await cur.execute(
                    "SELECT 1 FROM pg_extension WHERE extname = %s", (extension,)
                )
                if await cur.fetchone() is None:
                    raise ValueError(f"store extension missing: {extension}")
        try:
            await cur.execute(
                sql.SQL(
                    "SELECT component, version, digest, additive FROM {}.store_migrations"
                ).format(sql.Identifier(schema))
            )
        except (errors.UndefinedTable, errors.InsufficientPrivilege):
            raise ValueError("store migration required") from None
        installed = {(r[0], r[1]): (r[2], r[3]) for r in await cur.fetchall()}
        for component in components:
            _check_installed(component, installed)
        await _report_platform(cur, schema)

    @contextmanager
    def sharing(self, cur: AsyncCursor[Any]) -> Generator[None]:
        """Within the block, `run` on this source does its work on `cur`, in the transaction
        already open there, instead of taking a second connection from the pool: it commits
        or rolls back with that transaction and is not retried on its own."""
        held = _SHARED.set((self, cur))
        try:
            yield
        finally:
            _SHARED.reset(held)

    async def run(
        self, work: Callable[[AsyncCursor[Any]], Awaitable[T]], *, retry: bool = True
    ) -> T:
        """Run `work` in one transaction as the runtime role. `work` must be re-runnable: it
        may run up to three times when the database fails before COMMIT. A failure during
        COMMIT is `StoreUnavailable(ambiguous=True)` and is never retried. Cancelling the
        caller waits for the transaction to settle first, so a commit is never abandoned
        half way. Inside `sharing`, the work joins the shared transaction instead."""
        shared = _SHARED.get()
        if shared is not None and shared[0] is self:
            return await work(shared[1])
        task = asyncio.ensure_future(self._attempts(work, retry))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.wait({task})
            if not task.cancelled():
                task.exception()
            raise

    async def _attempts(
        self, work: Callable[[AsyncCursor[Any]], Awaitable[T]], retry: bool
    ) -> T:
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return await self._once(work)
            except StoreUnavailable:
                raise
            except errors.QueryCanceled:
                raise StoreUnavailable from None
            except RETRYABLE:
                if retry and attempt < ATTEMPTS:
                    await asyncio.sleep(random.uniform(0.02, 0.2))
                    continue
                raise StoreUnavailable from None
            except psycopg.Error:
                raise StoreUnavailable from None
        raise StoreUnavailable

    async def _once(self, work: Callable[[AsyncCursor[Any]], Awaitable[T]]) -> T:
        pool = await self._open()
        try:
            async with pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(self._setup)
                    result = await work(cur)
                try:
                    await conn.commit()
                except psycopg.Error:
                    raise StoreUnavailable(ambiguous=True) from None
                return result
        except PoolTimeout:
            raise StoreUnavailable(code=self._failure) from None


async def database_now(
    cur: AsyncCursor[Any], clock: Callable[[], datetime] | None
) -> datetime:
    """The time for stores whose protocol passes none: one SQL path for tests (an injected
    clock) and production (the database's own)."""
    await cur.execute(
        "SELECT COALESCE(%s::timestamptz, now())", (clock() if clock else None,)
    )
    row = await cur.fetchone()
    if row is None:
        raise StoreUnavailable
    now: datetime = row[0]
    return now


SCOPE = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}")


@dataclass(frozen=True)
class StoreFamily:
    source: ConnectionSource
    scope: str  # deployment.artifact.id

    def __post_init__(self) -> None:
        if not SCOPE.fullmatch(self.scope):
            raise ValueError("unsupported store scope")


async def _report_platform(cur: AsyncCursor[Any], schema: str) -> None:
    """Say at each start what the operator accepted with `--platform-extension`. A schema an
    older release migrated has no such table."""
    table = sql.Identifier(schema, PLATFORM_TABLE)
    await cur.execute("SELECT to_regclass(%s)", (table.as_string(cur),))
    if await cur.fetchone() == (None,):
        return
    await cur.execute(sql.SQL("SELECT extension FROM {} ORDER BY 1").format(table))
    for row in await cur.fetchall():
        LOG.warning(
            "every database role can execute the functions of extension %s; the operator "
            "accepted this",
            row[0],
        )


def _check_installed(
    component: Component, installed: dict[tuple[str, int], tuple[str, bool]]
) -> None:
    """Every migration this code knows is installed unchanged, and anything newer is
    additive, so an old instance keeps running against a schema a new one expanded."""
    for migration in component.migrations:
        found = installed.get((component.name, migration.version))
        if found is None:
            raise ValueError(f"store migration required: {component.name}")
        if found[0] != migration_digest(migration, component):
            raise ValueError(f"store migration differs: {component.name}")
    newest = max((m.version for m in component.migrations), default=0)
    for (name, version), (_, additive) in installed.items():
        if name == component.name and version > newest and not additive:
            raise ValueError(f"store migration not additive: {component.name}")
