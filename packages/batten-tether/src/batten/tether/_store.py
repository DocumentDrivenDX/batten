"""Tether's PostgreSQL store in a schema of its own (CONTRACT-033 store, ADR-021).

Two identities, as ADR-021 describes: a provisioning identity owns the schema, migrates it and
grants the runtime role what a running host needs; the runtime role opens the store and never
migrates or owns anything. Recovery after a restart runs as the runtime role
(`PostgresResources.recover_owner`)."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, LiteralString

from tether.client import Actor

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from tether.client.postgres import PostgresResources, StorageLimits

# psycopg comes with the `postgres` extra, and `tether.client.postgres` loads it too, so both
# are imported only when a store is used.
DEFAULT_SCHEMA = "batten_agent"
STORE_ACTOR = Actor(id="batten-agent-store")
NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
GRANTS: tuple[LiteralString, ...] = (
    "GRANT USAGE ON SCHEMA {schema} TO {role}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {role}",
    "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA {schema} TO {role}",
)


def _name(value: str, what: str) -> str:
    if NAME.fullmatch(value) is None:
        raise ValueError(f"invalid {what}")
    return value


@asynccontextmanager
async def _pool(conninfo: str, size: int) -> AsyncGenerator[AsyncConnectionPool[Any]]:
    from psycopg_pool import AsyncConnectionPool

    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo, min_size=0, max_size=size, open=False, timeout=5
    )
    await pool.open()
    try:
        yield pool
    finally:
        await pool.close()


def _source(pool: AsyncConnectionPool[Any]) -> Any:
    @asynccontextmanager
    async def source(actor: Actor, session_id: str | None) -> AsyncGenerator[Any]:
        async with pool.connection() as connection:
            yield connection

    return source


async def provision_agent_store(
    conninfo: str,
    *,
    runtime_role: str,
    schema: str = DEFAULT_SCHEMA,
    limits: StorageLimits | None = None,
) -> None:
    """Run as the provisioning identity: migrate Tether's schema (idempotent) and grant the
    runtime role the use of its tables and sequences, nothing more."""
    from tether.client.postgres import migrate

    schema, role = _name(schema, "schema"), _name(runtime_role, "role")
    async with _pool(conninfo, 2) as pool:
        await migrate(_source(pool), actor=STORE_ACTOR, schema=schema, limits=limits)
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
) -> AsyncGenerator[PostgresResources]:
    """Run as the runtime role: open the provisioned store, verifying its revision; it never
    migrates. Pass `resources.storage` as `AgentBindingConfig.storage`."""
    from tether.client.postgres import PostgresResources

    schema = _name(schema, "schema")
    async with _pool(conninfo, pool_size) as pool:
        resources = await PostgresResources.open(
            _source(pool), actor=STORE_ACTOR, schema=schema, limits=limits
        )
        try:
            yield resources
        finally:
            await resources.aclose()
