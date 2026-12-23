"""External PostgreSQL binding of the prepared application worker."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from batten.contracts import OperationCall
from batten.umf_postgres.hosted import (
    DatabaseUnreachable,
    HostedConnection,
    connect_once,
    require_tls_dsn,
)

from . import _emit, settled
from .app_worker import AppWorkerPostgres
from .prepared import PreparedCommand
from .provision import grant_runtime, preflight


class HostedWorkerPostgres(AppWorkerPostgres):
    installs_outbox = False
    bounds_inputs = False

    def __init__(
        self,
        worker: Path,
        source: Path,
        command: PreparedCommand,
        connection: HostedConnection | None,
        principals: Mapping[str, Mapping[str, Any]],
        messaging: _emit.StageTarget | None = None,
        *,
        ddl: tuple[str, ...] = (),
        entitlements: bool = False,
        allow_ungated_network: bool = False,
    ):
        """`connection` is None only for provisioning, which uses its own DSN. `entitlements`
        is True when the release declares them; only then does provisioning let the runtime
        login act as the batch role."""
        super().__init__(
            source.parent,
            command,
            worker,
            source,
            allow_ungated_network=allow_ungated_network,
        )
        if self.channels and messaging is None:
            raise ValueError("emitted channels need the stores schema for messaging")
        if messaging is not None:
            self.target = messaging
        self._hosted = connection
        self.principals = principals
        self.ddl = ddl
        self._entitled = entitlements

    def _runtime(self) -> HostedConnection:
        if self._hosted is None:
            raise ValueError("no runtime database connection")
        return self._hosted

    async def prepare(self) -> None:
        await settled(self._check_installation)

    async def prune(self, dsn: str | None = None) -> int:
        """Raises `DatabaseUnreachable` when the owner's login or the server was refused."""
        if dsn is None:
            raise ValueError("prune refused: a hosted store needs its owner's login")
        try:
            return await self._prune(dsn)
        except DatabaseUnreachable:
            raise  # the operator's command prints its code
        except psycopg.Error as error:
            raise ValueError(f"prune refused: {type(error).__name__}") from None

    async def aclose(self) -> None:
        pass  # The connection source is borrowed and each invocation closes its connection.

    @contextmanager
    def session(self, **options: Any) -> Generator[psycopg.Connection[Any], None, None]:
        with self._runtime().session(**options) as connection:
            yield connection

    def _check_installation(self) -> None:
        with self._runtime().connect() as db:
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
        with connect_once(administrator) as db:
            _emit.link(db, self.target)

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
        with connect_once(require_tls_dsn(administrator)) as db:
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
            grant_runtime(db, runtime_role, entitlements=self._entitled)

    def check(self, administrator: str, runtime_role: str | None) -> dict[str, Any]:
        """The provisioning preflight: codes only, nothing created."""
        with connect_once(require_tls_dsn(administrator)) as db:
            return preflight(db, runtime_role)

    def _accepts(self, call: OperationCall) -> bool:
        return call.actor.subject in self.principals

    def _receipt_identity(self, call: OperationCall) -> object:
        """Who called, as the worker saw them. A retry with the same key after the roles, or
        the groups the host passes, changed is refused as `invocation_conflict`."""
        identity = self.principals[call.actor.subject]
        found = [
            call.actor.subject,
            identity["id"],
            identity["key"],
            sorted(identity["roles"]),
        ]
        if "attributes" in identity:
            found.append(sorted(identity["attributes"].get("groups", [])))
        return found

    def _identity_input(self, call: OperationCall) -> dict[str, Any]:
        return {
            "identity": dict(self.principals[call.actor.subject]),
            "now": datetime.now(UTC).isoformat(),
        }


__all__ = ["HostedWorkerPostgres", "require_tls_dsn"]
