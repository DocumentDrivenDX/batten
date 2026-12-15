"""How a deployed host reaches its PostgreSQL: one place that checks TLS, fetches a fresh
password for every connection and retries a connect that failed before any statement."""

from __future__ import annotations

import asyncio
import random
import threading
import time
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

import psycopg
from batten.lakebase import LakebaseCredentials, LakebaseEndpoint, LakebaseError
from psycopg.conninfo import conninfo_to_dict, make_conninfo

LOGIN_REJECTED = "database_login_rejected"
AUTH_FAILURES = frozenset({"28P01", "28000"})
STARTING = frozenset({"57P03", "53300"})  # cannot_connect_now, too_many_connections
DELAYS = (0.25, 1.0)


def require_tls_dsn(dsn: str) -> str:
    try:
        options = conninfo_to_dict(dsn)
    except psycopg.Error:
        raise ValueError("invalid PostgreSQL connection settings") from None
    host = options.get("host", "")
    if (
        not isinstance(host, str)
        or not host
        or host.startswith(("/", "@"))
        or options.get("sslmode") != "verify-full"
    ):
        raise ValueError(
            "Databricks PostgreSQL requires a host and sslmode=verify-full"
        )
    return dsn


class NotConnected(Exception):
    """No session was made, so nothing was sent: a write is safe to report as unavailable."""


# Lakebase refuses a bad or aged token without a SQLSTATE and without the words "password
# authentication failed" (measured on the dev workspace): "Provided authentication token is
# not a valid JWT encoding" and "OAuth: User is not authorized".
REJECTIONS = ("authentication failed", "authentication token", "oauth: ")


class DatabaseUnreachable(psycopg.OperationalError):
    """No session was made. Its text is only `code`: libpq's own text can name a host or a
    login, and errors reach logs."""

    def __init__(self, code: str, sqlstate: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        if sqlstate is not None:
            self.sqlstate = sqlstate


def _rejected(error: psycopg.Error) -> bool:
    """libpq reports a failed login without a SQLSTATE, so the message is read too."""
    text = str(error).lower()
    return error.sqlstate in AUTH_FAILURES or any(m in text for m in REJECTIONS)


def connection_failure(error: Exception) -> str:
    """Why the database could not be reached, as a code for a terminal or a log."""
    if isinstance(error, (LakebaseError, DatabaseUnreachable)):
        return error.code
    if not isinstance(error, psycopg.Error):
        return "database_unavailable"
    if _rejected(error):
        return LOGIN_REJECTED
    return f"database_unavailable ({error.sqlstate or 'no SQLSTATE'})"


def unreachable(error: psycopg.Error) -> DatabaseUnreachable:
    return DatabaseUnreachable(connection_failure(error), error.sqlstate)


def connect_once(
    dsn: str,
    *,
    autocommit: bool = False,
    connect_timeout: int = 10,
    password: str | None = None,
) -> psycopg.Connection[Any]:
    """One connection for one administrative step. Raises `DatabaseUnreachable`."""
    try:
        return psycopg.connect(
            dsn,
            autocommit=autocommit,
            connect_timeout=connect_timeout,
            password=password,
        )
    except psycopg.Error as error:
        raise unreachable(error) from None


def _retryable(error: psycopg.OperationalError) -> bool:
    return error.sqlstate is None or error.sqlstate in STARTING


class ConnectionSlots:
    """At most `limit` holders at once, first come first served. One prepared worker waits on
    a thread and a table call waits on the event loop, and both count against the same
    limit. A waiter that is cancelled gives its place, or the slot it was just handed, to
    the next one."""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("invalid connection limits")
        self._free = limit
        self._waiting: deque[Future[None]] = deque()
        self._lock = threading.Lock()

    def _claim(self) -> Future[None] | None:
        """None when a slot was free and is now held, otherwise what to wait for."""
        with self._lock:
            if self._free > 0:
                self._free -= 1
                return None
            turn: Future[None] = Future()
            self._waiting.append(turn)
            return turn

    def _release(self) -> None:
        with self._lock:
            while self._waiting:
                turn = self._waiting.popleft()
                if turn.set_running_or_notify_cancel():
                    turn.set_result(None)
                    return
            self._free += 1

    def _abandon(self, turn: Future[None]) -> None:
        if not turn.cancel():  # the slot was handed over before the waiter left
            self._release()

    @contextmanager
    def hold(self) -> Generator[None, None, None]:
        turn = self._claim()
        if turn is not None:
            try:
                turn.result()
            except BaseException:
                self._abandon(turn)
                raise
        try:
            yield
        finally:
            self._release()

    @asynccontextmanager
    async def ahold(self) -> AsyncGenerator[None, None]:
        turn = self._claim()
        if turn is not None:
            try:
                await asyncio.wrap_future(turn)
            except BaseException:
                self._abandon(turn)
                raise
        try:
            yield
        finally:
            self._release()


@dataclass
class _Attempts:
    attempt: int = 0
    invalidated: bool = False


@dataclass(frozen=True)
class HostedConnection:
    """`conninfo` carries no password for Lakebase; `password` supplies it per attempt. A
    DSN deployment keeps its password in the DSN and sets `password` to None.

    Only a failure before a session exists is retried, so a retry can never repeat a write.
    A rejected password calls `invalidate` and retries once (a token that aged out between
    mint and login)."""

    conninfo: str
    password: Callable[[], str] | None = None
    invalidate: Callable[[], None] | None = None
    connect_timeout_s: int = 10
    connect_attempts: int = 3
    max_concurrent: int = 8
    opener: Callable[..., psycopg.Connection[Any]] = psycopg.connect
    sleep: Callable[[float], None] = time.sleep
    _slots: ConnectionSlots = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.connect_attempts < 1:
            raise ValueError("invalid connection limits")
        object.__setattr__(self, "_slots", ConnectionSlots(self.max_concurrent))

    def fresh_dsn(self) -> str:
        """The connection string with a password asked for now, for a provisioning step
        that opens its own connection at once. Keep it only for that step."""
        if self.password is None:
            return self.conninfo
        return make_conninfo(self.conninfo, password=self.password())

    @property
    def async_password(self) -> Callable[[], Awaitable[str]] | None:
        """The same password for the store family's pool, which asks from async code."""
        sync = self.password
        if sync is None:
            return None

        async def ask() -> str:
            return await asyncio.to_thread(sync)

        return ask

    def _retry_after(self, error: psycopg.OperationalError, state: _Attempts) -> float:
        """Seconds to wait before another attempt, or raise `DatabaseUnreachable`."""
        if _rejected(error) and self.invalidate is not None and not state.invalidated:
            state.invalidated = True
            self.invalidate()
            return 0.0
        state.attempt += 1
        if (
            _rejected(error)
            or not _retryable(error)
            or state.attempt >= self.connect_attempts
        ):
            raise unreachable(error) from None
        return DELAYS[min(state.attempt, len(DELAYS)) - 1] * random.uniform(0.8, 1.2)

    def connect(self, **options: Any) -> psycopg.Connection[Any]:
        """Open a connection; raises `DatabaseUnreachable` (or `LakebaseError` when no
        credential can be minted) when no session could be made."""
        require_tls_dsn(self.conninfo)
        state = _Attempts()
        while True:
            try:
                extra = {} if self.password is None else {"password": self.password()}
                return self.opener(
                    self.conninfo,
                    connect_timeout=self.connect_timeout_s,
                    **extra,
                    **options,
                )
            except psycopg.OperationalError as error:
                self.sleep(self._retry_after(error, state))

    async def aconnect(self, **options: Any) -> psycopg.AsyncConnection[Any]:
        """`connect` for async code (the same retries)."""
        require_tls_dsn(self.conninfo)
        state = _Attempts()
        while True:
            try:
                kwargs: dict[str, Any] = {
                    **options,
                    "connect_timeout": self.connect_timeout_s,
                }
                if self.password is not None:
                    kwargs["password"] = await asyncio.to_thread(self.password)
                return await psycopg.AsyncConnection.connect(self.conninfo, **kwargs)
            except psycopg.OperationalError as error:
                await asyncio.sleep(self._retry_after(error, state))

    @contextmanager
    def session(self, **options: Any) -> Generator[psycopg.Connection[Any], None, None]:
        """A connection that commits on success, rolls back on error and always closes,
        counted against `max_concurrent` so a burst cannot open unbounded connections.
        Failing to connect raises `NotConnected`; anything raised inside the block is the
        caller's."""
        with self._slots.hold():
            try:
                connection = self.connect(**options)
            except (psycopg.OperationalError, LakebaseError):
                raise NotConnected from None
            with connection:
                yield connection

    @asynccontextmanager
    async def asession(
        self, **options: Any
    ) -> AsyncGenerator[psycopg.AsyncConnection[Any], None]:
        """A connection for async code, counted against the same `max_concurrent` and always
        closed. It neither commits nor translates errors: the caller owns the transaction
        and sees what `aconnect` raises."""
        async with self._slots.ahold():
            connection = await self.aconnect(**options)
            try:
                yield connection
            finally:
                await connection.close()


def lakebase_connection(
    endpoint: LakebaseEndpoint,
    credentials: LakebaseCredentials,
    *,
    root_cert: str | None = None,
) -> HostedConnection:
    """`verify-full` against the operating system's trust store (libpq 16 or later), or
    against the CA file `root_cert` names."""
    root = root_cert or ("system" if psycopg.pq.version() >= 160000 else None)
    options: dict[str, Any] = {
        "host": endpoint.host,
        "port": endpoint.port,
        "dbname": endpoint.database,
        "user": endpoint.user,
        "sslmode": "verify-full",
    }
    if root is not None:
        options["sslrootcert"] = root
    return HostedConnection(
        make_conninfo(**options), credentials.password_sync, credentials.invalidate
    )


def dsn_connection(dsn: str) -> HostedConnection:
    return HostedConnection(require_tls_dsn(dsn))


def connected(database: HostedConnection | str) -> HostedConnection:
    """A connection, or a DSN that carries its own password, as one type."""
    return HostedConnection(database) if isinstance(database, str) else database


__all__ = [
    "LOGIN_REJECTED",
    "ConnectionSlots",
    "DatabaseUnreachable",
    "HostedConnection",
    "NotConnected",
    "connect_once",
    "connected",
    "connection_failure",
    "dsn_connection",
    "lakebase_connection",
    "require_tls_dsn",
    "unreachable",
]
