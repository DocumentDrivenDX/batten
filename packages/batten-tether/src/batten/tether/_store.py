"""Tether's PostgreSQL store in a schema of its own (CONTRACT-033 store, ADR-021).

Two identities, as ADR-021 describes: a provisioning identity owns the schema, migrates it and
grants the runtime role what a running host needs; the runtime role opens the store and never
migrates or owns anything. Recovery after a restart runs as the runtime role
(`PostgresResources.recover_owner`).

`failure_code` turns the error of a failed connection into the code of `AgentStoreUnavailable`;
without it the code is the SQLSTATE. `password` is asked for a fresh credential on every new connection, so a token that lives an hour
never outlives its place in the pool. `lakebase_endpoint` says the server is that Lakebase
endpoint: Tether refuses a server whose durability settings are not the ones it expects, and
Lakebase's differ from a plain PostgreSQL's because its storage layer makes writes durable."""

from __future__ import annotations

import re
import selectors
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from time import monotonic
from typing import TYPE_CHECKING, Any, LiteralString, NoReturn
from weakref import WeakKeyDictionary

from tether.client import Actor, ClientLimits, CommitUnknown, StoreError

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
TURN_ENTRIES = 2_000
"""What an operator who sets no `max_lookup_entries` gets. A turn of the default `max_steps` with
one tool call in each step stores about 460 entries, and before Tether 0.4.1 about 1,640;
Tether's own default is 1,000."""
MAX_LIFETIME_S = 2_700  # under the one-hour Lakebase token
MAX_IDLE_S = 300
CHECK_IDLE_S = 5.0
"""The server is asked whether a pooled connection is alive, which is a round trip, only when it
was last taken this long ago. A turn takes one for each of its gates. A server that ends a
connection sooner is still noticed: see `_heard`."""
MAX_ROLE_BYTES = 63
Password = Callable[[], Awaitable[str]]
FailureCode = Callable[[Exception], str]


def turn_entries(limits: ClientLimits | None, default: int = TURN_ENTRIES) -> int:
    """The operator's `max_lookup_entries`, or `default` when they set none."""
    if limits is None or "max_lookup_entries" not in limits.model_fields_set:
        return default
    return limits.max_lookup_entries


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


class AgentStoreUnavailable(ValueError):
    """No connection to the agent store could be made. `code` says why and carries none of the
    server's own text."""

    def __init__(self, code: str) -> None:
        super().__init__(f"agent store unavailable: {code}")
        self.code = code


def _code(error: Exception) -> str:
    return f"database_unavailable ({getattr(error, 'sqlstate', None) or 'no SQLSTATE'})"


class _Attempts:
    """What the pool's last attempt to connect came to. The pool retries a failed one until a
    caller has waited too long, and then says only that it timed out."""

    def __init__(self, failure_code: FailureCode | None) -> None:
        self.describe = failure_code or _code
        self.code = "database_unavailable"

    def failed(self, error: Exception) -> NoReturn:
        """Raise in place of `error`, which the pool would log: it can name a host or login."""
        from psycopg import OperationalError

        self.code = self.describe(error)
        raise OperationalError(self.code) from None


def _connection_class(
    password: Password | None, attempts: _Attempts
) -> type[AsyncConnection[Any]]:
    """Asks for a fresh password on every new connection."""
    from psycopg import AsyncConnection

    class Fresh(AsyncConnection[Any]):
        @classmethod
        async def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:
            try:
                if password is not None:
                    kwargs["password"] = await password()
                return await super().connect(conninfo, **kwargs)
            except Exception as error:
                attempts.failed(error)

    return Fresh


def _heard(connection: AsyncConnection[Any]) -> bool:
    """Whether the server sent something, or closed, while nobody used the connection. It asks
    the local socket only. A peer that vanished without a word is not heard."""
    with selectors.DefaultSelector() as selector:
        selector.register(connection.fileno(), selectors.EVENT_READ)
        return bool(selector.select(0))


@asynccontextmanager
async def _pool(
    conninfo: str, size: int, password: Password | None, attempts: _Attempts
) -> AsyncGenerator[AsyncConnectionPool[Any]]:
    from psycopg import Error
    from psycopg_pool import AsyncConnectionPool

    taken: WeakKeyDictionary[AsyncConnection[Any], float] = WeakKeyDictionary()

    async def check(connection: AsyncConnection[Any]) -> None:
        last, now = taken.get(connection), monotonic()
        taken[connection] = now
        recent = last is not None and now - last < CHECK_IDLE_S
        try:
            if recent and not _heard(connection):
                return
            await AsyncConnectionPool.check_connection(connection)
        except Error as error:
            attempts.failed(error)

    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo,
        min_size=0,
        max_size=size,
        open=False,
        timeout=5,
        max_lifetime=MAX_LIFETIME_S,
        max_idle=MAX_IDLE_S,
        connection_class=_connection_class(password, attempts),
        kwargs={"application_name": "batten.agent"},
        check=check,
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
        self,
        pool: AsyncConnectionPool[Any],
        profile: PostgresDurabilityProfile,
        attempts: _Attempts,
    ) -> None:
        self._pool, self.durability_profile = pool, profile
        self.attempts, self.waiting = attempts, False

    @asynccontextmanager
    async def __call__(
        self, actor: Actor, session_id: str | None, /
    ) -> AsyncGenerator[Any]:
        self.waiting = True  # and still so if the wait fails or is cancelled
        async with self._pool.connection() as connection:
            self.waiting = False
            yield connection


@contextmanager
def _refusals(source: _Source) -> Generator[None]:
    """A store that cannot be provisioned or opened is a `ValueError` with a code, like the
    other stores' refusals, and `AgentStoreUnavailable` when no connection could be made. It
    never carries the connection string."""
    import psycopg

    try:
        yield
    except (StoreError, CommitUnknown, psycopg.Error, TimeoutError) as error:
        if source.waiting:
            raise AgentStoreUnavailable(source.attempts.code) from None
        if isinstance(error, (StoreError, CommitUnknown)):
            raise ValueError(f"agent store refused: {error}") from None
        code = getattr(error, "sqlstate", None) or "unavailable"
        raise ValueError(f"agent store refused: {code}") from None


async def provision_agent_store(
    conninfo: str,
    *,
    runtime_role: str,
    schema: str = DEFAULT_SCHEMA,
    limits: StorageLimits | None = None,
    password: Password | None = None,
    lakebase_endpoint: str | None = None,
    failure_code: FailureCode | None = None,
) -> None:
    """Run as the provisioning identity: migrate Tether's schema (idempotent) and grant the
    runtime role the use of its tables and sequences, nothing more."""
    from tether.client.postgres import migrate

    schema, role = _schema(schema), _role(runtime_role)
    profile = _profile(lakebase_endpoint)
    attempts = _Attempts(failure_code)
    async with _pool(conninfo, 2, password, attempts) as pool:
        source = _Source(pool, profile, attempts)
        with _refusals(source):
            await migrate(
                source,
                actor=STORE_ACTOR,
                schema=schema,
                limits=limits,
                durability_profile=profile,
            )
            async with source(STORE_ACTOR, None) as connection:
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
    client_limits: ClientLimits | None = None,
    pool_size: int = 8,
    password: Password | None = None,
    lakebase_endpoint: str | None = None,
    failure_code: FailureCode | None = None,
) -> AsyncGenerator[PostgresResources]:
    """Run as the runtime role: open the provisioned store, verifying its revision; it never
    migrates. Pass `resources.storage` as `AgentBindingConfig.storage`, and the same
    `client_limits` here as there: the store's `page_limit` is raised to what they read.
    `limits` without `client_limits` are used as they are."""
    from tether.client.postgres import PostgresResources, StorageLimits

    if limits is None or client_limits is not None:
        limits = limits or StorageLimits()
        entries = max(limits.page_limit, turn_entries(client_limits))
        limits = limits.model_copy(update={"page_limit": entries})

    schema, profile = _schema(schema), _profile(lakebase_endpoint)
    attempts = _Attempts(failure_code)
    async with _pool(conninfo, pool_size, password, attempts) as pool:
        source = _Source(pool, profile, attempts)
        with _refusals(source):
            resources = await PostgresResources.open(
                source,
                actor=STORE_ACTOR,
                schema=schema,
                limits=limits,
                durability_profile=profile,
            )
        try:
            yield resources
        finally:
            await resources.aclose()
