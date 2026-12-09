"""External PostgreSQL binding of the prepared application worker."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from batten.contracts import OperationCall
from batten.umf_postgres.hosted import HostedConnection, require_tls_dsn

from . import settled
from .app_worker import AppWorkerPostgres
from .prepared import PreparedCommand
from .provision import grant_runtime, preflight


class HostedWorkerPostgres(AppWorkerPostgres):
    def __init__(
        self,
        worker: Path,
        source: Path,
        command: PreparedCommand,
        connection: HostedConnection | None,
        principals: dict[str, dict[str, Any]],
        *,
        ddl: tuple[str, ...] = (),
    ):
        """`connection` is None only for provisioning, which uses its own DSN."""
        super().__init__(source.parent, command, worker, source)
        self._hosted = connection
        self.principals = principals
        self.ddl = ddl

    def _runtime(self) -> HostedConnection:
        if self._hosted is None:
            raise ValueError("no runtime database connection")
        return self._hosted

    async def prepare(self) -> None:
        await settled(self._check_installation)

    async def aclose(self) -> None:
        pass  # The connection source is borrowed and each invocation closes its connection.

    @contextmanager
    def _session(self) -> Generator[psycopg.Connection[Any], None, None]:
        with self._runtime().session() as connection:
            yield connection

    def _check_installation(self) -> None:
        with self._runtime().connect() as db:
            if db.info.server_version // 10000 != 18:
                raise ValueError("PostgreSQL 18 required")
            db.execute("SET LOCAL ROLE batten_guard_runner")
            row = db.execute("SELECT digest FROM batten_guard.installation").fetchone()
            if row != (self.command.digest,):
                raise ValueError("hosted database installation pin differs")

    def provision(
        self,
        administrator: str,
        runtime_role: str,
        *,
        seed: bool,
        adopt_roles: bool = False,
    ) -> None:
        if not self.ddl:
            raise ValueError("an approved PostgreSQL installation plan is required")
        with psycopg.connect(require_tls_dsn(administrator), connect_timeout=10) as db:
            self._install(db, self.ddl, seed=seed, adopt_roles=adopt_roles)
            db.execute(
                "CREATE TABLE batten_guard.installation (digest text PRIMARY KEY)"
            )
            db.execute(
                "INSERT INTO batten_guard.installation VALUES (%s)",
                (self.command.digest,),
            )
            db.execute(
                "GRANT SELECT ON batten_guard.installation TO batten_guard_runner"
            )
            grant_runtime(db, runtime_role)

    def check(self, administrator: str, runtime_role: str | None) -> dict[str, Any]:
        """The provisioning preflight: codes only, nothing created."""
        with psycopg.connect(require_tls_dsn(administrator), connect_timeout=10) as db:
            return preflight(db, runtime_role)

    def _accepts(self, call: OperationCall) -> bool:
        return call.actor.subject in self.principals

    def _receipt_identity(self, call: OperationCall) -> object:
        identity = self.principals[call.actor.subject]
        return [
            call.actor.subject,
            identity["id"],
            identity["key"],
            sorted(identity["roles"]),
        ]

    def _identity_input(self, call: OperationCall) -> dict[str, Any]:
        return {
            "identity": self.principals[call.actor.subject],
            "now": datetime.now(UTC).isoformat(),
        }


__all__ = ["HostedWorkerPostgres", "require_tls_dsn"]
