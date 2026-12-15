"""Tether's PostgreSQL store in a schema of its own (CONTRACT-033 store, ADR-021).

Two identities, as ADR-021 describes: a provisioning identity owns the schema, migrates it and
grants the runtime role what a running host needs; the runtime role opens the store and never
migrates or owns anything. Recovery after a restart runs as the runtime role
(`PostgresResources.recover_owner`).

`password` is asked for a fresh credential on every new connection, so a token that lives an hour
never outlives its place in the pool. `lakebase_endpoint` says the server is that Lakebase
endpoint: Tether refuses a server whose durability settings are not the ones it expects, and
Lakebase's differ from a plain PostgreSQL's because its storage layer makes writes durable."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from typing import TYPE_CHECKING, Any, LiteralString

from tether.client import Actor, CommitUnknown, StoreError

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from tether.client.postgres import (
        PostgresDurabilityProfile,
        PostgresResources,
        StorageLimits,
    )

# psycopg comes with the `postgres` extra, and `tether.client.postgres` loads it too, so both
# are imported only when a store is used.
DEFAULT_SCHEMA = "batten_agent"
STORE_ACTOR = Actor(id="batten-agent-store")
NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
GRANTS: tuple[LiteralString, ...] = (
    "GRANT USAGE ON SCHEMA {schema} TO {role}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}",
    "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {schema} FROM PUBLIC",
    "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {schema} TO {role}",
)
MAX_LIFETIME_S = 2_700  # under the one-hour Lakebase token
MAX_IDLE_S = 300
MAX_ROLE_BYTES = 63
Password = Callable[[], Awaitable[str]]


def _schema(value: str) -> str:
    if NAME.fullmatch(value) is None:
        raise ValueError("invalid schema")
    return value


def _role(value: str) -> str:
    """Any PostgreSQL role name: a Databricks App's role is its client ID, which starts with
    a digit and has hyphens. It is quoted wherever it is used."""
    if not value or "\0" in value or len(value.encode()) > MAX_ROLE_BYTES:
        raise ValueError("invalid role")
    return value


def _connection_class(password: Password | None) -> type[AsyncConnection[Any]]:
    """Asks for a fresh password, and drops the server's text from a failure: the pool logs
    it, and it can name a host or a login."""
    from psycopg import AsyncConnection, Error, OperationalError

    class Fresh(AsyncConnection[Any]):
        @classmethod
        async def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:
            if password is not None:
                kwargs["password"] = await password()
            try:
                return await super().connect(conninfo, **kwargs)
            except Error as error:
                code = error.sqlstate or "no SQLSTATE"
            raise OperationalError(f"database_unavailable ({code})")

    return Fresh


@asynccontextmanager
async def _pool(
    conninfo: str, size: int, password: Password | None
) -> AsyncGenerator[AsyncConnectionPool[Any]]:
    from psycopg_pool import AsyncConnectionPool

    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo,
        min_size=0,
        max_size=size,
        open=False,
        timeout=5,
        max_lifetime=MAX_LIFETIME_S,
        max_idle=MAX_IDLE_S,
        connection_class=_connection_class(password),
        kwargs={"application_name": "batten.agent"},
        check=AsyncConnectionPool.check_connection,
        name="batten.agent",
    )
    await pool.open()
    try:
        yield pool
    finally:
        await pool.close()


def _profile(lakebase_endpoint: str | None) -> PostgresDurabilityProfile:
    from tether.client.postgres import (
        NATIVE_POSTGRES_PROFILE,
        PostgresDurabilityProfile,
    )

    if lakebase_endpoint is None:
        return NATIVE_POSTGRES_PROFILE
    return PostgresDurabilityProfile("databricks-lakebase-pg18", lakebase_endpoint)


class _Source:
    """The pool as Tether's connection source. `durability_profile` is how Tether checks that
    the source and its caller mean the same server."""

    def __init__(
        self, pool: AsyncConnectionPool[Any], profile: PostgresDurabilityProfile
    ) -> None:
        self._pool, self.durability_profile = pool, profile

    @asynccontextmanager
    async def __call__(
        self, actor: Actor, session_id: str | None, /
    ) -> AsyncGenerator[Any]:
        async with self._pool.connection() as connection:
            yield connection


@contextmanager
def _refusals() -> Generator[None]:
    """A store that cannot be provisioned or opened is a `ValueError` with a code, like the
    other stores' refusals. It never carries the connection string."""
    import psycopg

    try:
        yield
    except (StoreError, CommitUnknown) as error:
        raise ValueError(f"agent store refused: {error}") from error
    except psycopg.Error as error:
        code = error.sqlstate or "unavailable"
        raise ValueError(f"agent store refused: {code}") from None


async def provision_agent_store(
    conninfo: str,
    *,
    runtime_role: str,
    schema: str = DEFAULT_SCHEMA,
    limits: StorageLimits | None = None,
    password: Password | None = None,
    lakebase_endpoint: str | None = None,
) -> None:
    """Run as the provisioning identity: migrate Tether's schema (idempotent) and grant the
    runtime role the use of its tables and sequences, nothing more."""
    from tether.client.postgres import migrate

    schema, role = _schema(schema), _role(runtime_role)
    profile = _profile(lakebase_endpoint)
    async with _pool(conninfo, 2, password) as pool:
        with _refusals():
            await migrate(
                _Source(pool, profile),
                actor=STORE_ACTOR,
                schema=schema,
                limits=limits,
                durability_profile=profile,
            )
            async with pool.connection() as connection:
                await _grant(connection, schema, role)


async def _grant(connection: AsyncConnection[Any], schema: str, role: str) -> None:
    from psycopg import sql

    names = {"schema": sql.Identifier(schema), "role": sql.Identifier(role)}
    for statement in GRANTS:
        await connection.execute(sql.SQL(statement).format(**names))
    await connection.commit()


@asynccontextmanager
async def agent_store(
    conninfo: str,
    *,
    schema: str = DEFAULT_SCHEMA,
    limits: StorageLimits | None = None,
    pool_size: int = 8,
    password: Password | None = None,
    lakebase_endpoint: str | None = None,
) -> AsyncGenerator[PostgresResources]:
    """Run as the runtime role: open the provisioned store, verifying its revision; it never
    migrates. Pass `resources.storage` as `AgentBindingConfig.storage`."""
    from tether.client.postgres import PostgresResources

    schema, profile = _schema(schema), _profile(lakebase_endpoint)
    async with _pool(conninfo, pool_size, password) as pool:
        with _refusals():
            resources = await PostgresResources.open(
                _Source(pool, profile),
                actor=STORE_ACTOR,
                schema=schema,
                limits=limits,
                durability_profile=profile,
            )
        try:
            yield resources
        finally:
            await resources.aclose()
