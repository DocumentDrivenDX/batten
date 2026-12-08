"""External PostgreSQL binding of the prepared application worker."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from batten.contracts import OperationCall
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from . import _emit, settled
from .app_worker import AppWorkerPostgres
from .prepared import PreparedCommand, _ddl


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


class HostedWorkerPostgres(AppWorkerPostgres):
    installs_outbox = False

    def __init__(
        self,
        worker: Path,
        source: Path,
        command: PreparedCommand,
        dsn: str,
        principals: dict[str, dict[str, Any]],
        messaging: _emit.StageTarget | None = None,
    ):
        super().__init__(source.parent, command, worker, source)
        if self.channels and messaging is None:
            raise ValueError("emitted channels need the stores schema for messaging")
        if messaging is not None:
            self.target = messaging
        self._uri = make_conninfo(dsn, connect_timeout=5)
        self.principals = principals

    async def prepare(self) -> None:
        await settled(self._check_installation)

    async def aclose(self) -> None:
        pass  # The connection source is borrowed and each invocation closes its connection.

    def _check_installation(self) -> None:
        with psycopg.connect(self._uri, connect_timeout=5) as db:
            if db.info.server_version // 10000 != 18:
                raise ValueError("PostgreSQL 18 required")
            db.execute("SET LOCAL ROLE batten_guard_runner")
            row = db.execute("SELECT digest FROM batten_guard.installation").fetchone()
            if row != (self.command.digest,):
                raise ValueError("hosted database installation pin differs")
            if self.channels:
                _emit.verify(db, self.target)

    def link_outbox(self, administrator: str) -> None:
        """Pair the guard schema with the outbox in the stores schema, as the administrator.

        Run it after the stores migration installed the messaging component. It is separate
        from `provision` because the outbox belongs to the stores binding, not to this worker."""
        if not self.channels:
            return
        with psycopg.connect(administrator, connect_timeout=5) as db:
            _emit.link(db, self.target)

    def provision(self, administrator: str, runtime_role: str, *, seed: bool) -> None:
        steps = _ddl(self.command)
        with psycopg.connect(administrator, connect_timeout=5) as db:
            self._install(db, steps, seed=seed)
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
            db.execute(
                sql.SQL("GRANT batten_guard_runner TO {}").format(
                    sql.Identifier(runtime_role)
                )
            )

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
