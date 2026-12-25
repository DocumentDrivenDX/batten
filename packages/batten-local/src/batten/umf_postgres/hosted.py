from __future__ import annotations

import asyncio
import random
import re
import threading
import time
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
from batten.lakebase import LakebaseCredentials, LakebaseEndpoint, LakebaseError
from psycopg.conninfo import conninfo_to_dict, make_conninfo

LOGIN_REJECTED = "database_login_rejected"
AUTH_FAILURES = frozenset({"28P01", "28000"})
STARTING = frozenset({"57P03", "53300"})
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
    pass


REJECTIONS = ("authentication failed", "authentication token", "oauth: ")
UNVERIFIED = (
    "certificate verify failed",
    "root certificate file",
    "system root certificate",
)
# https://github.com/postgres/postgres/blob/REL_18_STABLE/src/interfaces/libpq/fe-secure-common.c
UNNAMED = re.compile(
    r'server certificate for ".*" (\(and \d+ other names?\) )?does not match host name "'
    r"|could not get server's host name from server certificate"
)
CERTIFICATE_HOST_MISMATCH = (
    "database_certificate_host_mismatch: the server's certificate does not name the "
    "host the connection was made to"
)
CERTIFICATE_UNVERIFIED = (
    "database_certificate_unverified: the server's certificate did not verify against "
    "the root store (the locked certifi bundle, or BATTEN_LAKEBASE_CA_FILE when set)"
)


class DatabaseUnreachable(psycopg.OperationalError):
    def __init__(self, code: str, sqlstate: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        if sqlstate is not None:
            self.sqlstate = sqlstate


def _rejected(error: psycopg.Error) -> bool:
    text = str(error).lower()
    return error.sqlstate in AUTH_FAILURES or any(m in text for m in REJECTIONS)


def connection_failure(error: Exception) -> str:
    if isinstance(error, (LakebaseError, DatabaseUnreachable)):
        return error.code
    if not isinstance(error, psycopg.Error):
        return "database_unavailable"
    if _rejected(error):
        return LOGIN_REJECTED
    if UNNAMED.search(str(error)):
        return CERTIFICATE_HOST_MISMATCH
    if any(text in str(error).lower() for text in UNVERIFIED):
        return CERTIFICATE_UNVERIFIED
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
    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("invalid connection limits")
        self._free = limit
        self._waiting: deque[Future[None]] = deque()
        self._lock = threading.Lock()

    def _claim(self) -> Future[None] | None:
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
        if not turn.cancel():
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
        if self.password is None:
            return self.conninfo
        return make_conninfo(self.conninfo, password=self.password())

    @property
    def async_password(self) -> Callable[[], Awaitable[str]] | None:
        sync = self.password
        if sync is None:
            return None

        async def ask() -> str:
            return await asyncio.to_thread(sync)

        return ask

    def _retry_after(self, error: psycopg.OperationalError, state: _Attempts) -> float:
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
        async with self._slots.ahold():
            connection = await self.aconnect(**options)
            try:
                yield connection
            finally:
                await connection.close()


def root_store(override: str | None) -> str:
    """The roots a Lakebase server certificate is verified against: the operator's file,
    or the locked certifi bundle. Never the TLS library's default paths, which the
    bundled libpq of `psycopg-binary` resolves inside its own build tree."""
    import certifi

    path = Path(override or certifi.where())
    try:
        with path.open("rb") as bundle:
            bundle.read(1)
    except OSError as error:
        raise ValueError(
            f"the root certificate bundle {path} cannot be read: {error.strerror}"
        ) from None
    return str(path)


def lakebase_connection(
    endpoint: LakebaseEndpoint,
    credentials: LakebaseCredentials,
    *,
    root_cert: str | None = None,
) -> HostedConnection:
    options: dict[str, Any] = {
        "host": endpoint.host,
        "port": endpoint.port,
        "dbname": endpoint.database,
        "user": endpoint.user,
        "sslmode": "verify-full",
        "sslrootcert": root_store(root_cert),
    }
    return HostedConnection(
        make_conninfo(**options), credentials.password_sync, credentials.invalidate
    )


def dsn_connection(dsn: str) -> HostedConnection:
    return HostedConnection(require_tls_dsn(dsn))


def connected(database: HostedConnection | str) -> HostedConnection:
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
