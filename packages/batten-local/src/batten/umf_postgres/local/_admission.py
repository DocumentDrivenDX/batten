"""The bundled worker's database-local release pin and migration lock."""

import os
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import psycopg
from pgserver.postgres_server import PostgresServer, get_server
from pgserver.utils import process_is_running

from . import settled
from ._additive import apply_additions
from .prepared import GuardedPostgres, PreparedCommand, tables_digest

_LOCK = 170087
_DATABASE_PIN = "database-managed"


def lock(db: psycopg.Connection[Any], *, shared: bool) -> None:
    statement = (
        "SELECT pg_try_advisory_lock_shared(%s)"
        if shared
        else "SELECT pg_try_advisory_lock(%s)"
    )
    row = db.execute(statement, (_LOCK,)).fetchone()
    if row != (True,):
        raise ValueError("the local store is in use; stop the host before re-admission")


def _pin_table(db: psycopg.Connection[Any]) -> bool:
    return db.execute(
        "SELECT to_regclass('batten_guard.local_release') IS NOT NULL"
    ).fetchone() == (True,)


def check(db: psycopg.Connection[Any], data: Path, digest: str) -> None:
    if _pin_table(db):
        current = db.execute("SELECT digest FROM batten_guard.local_release").fetchone()
    else:
        current = ((data / "prepared.sha256").read_text(),)
    if current != (digest,):
        raise ValueError(
            "installed release digest differs; use --readmit for a forward-compatible build"
        )


def _adopt(db: psycopg.Connection[Any], data: Path) -> None:
    with db.transaction():
        if _pin_table(db):
            return
        table_pin = data / "tables.sha256"
        if not table_pin.is_file():
            raise ValueError("this store records no table digest; cannot readmit")
        db.execute("""
            CREATE TABLE batten_guard.local_release (
                singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                digest text NOT NULL, tables_digest text NOT NULL
            )
        """)
        db.execute(
            "INSERT INTO batten_guard.local_release (digest, tables_digest) VALUES (%s, %s)",
            ((data / "prepared.sha256").read_text(), table_pin.read_text()),
        )


def readmit(
    db: psycopg.Connection[Any],
    data: Path,
    command: PreparedCommand,
    ddl: Sequence[str],
    grant: Callable[[psycopg.Connection[Any]], None],
    verify: Callable[[psycopg.Connection[Any]], None],
    check_snapshot: Callable[[psycopg.Connection[Any]], None],
    check_hosts: Callable[[], None],
) -> None:
    lock(db, shared=False)
    check_hosts()
    _adopt(db, data)
    deployment = tables_digest(ddl)

    def show(changes: list[str]) -> None:
        print(
            f"Readmit {command.digest} (includes worker and app authorization): "
            f"{', '.join(changes) or 'tables unchanged'}",
            flush=True,
        )

    with db.transaction():
        verify(db)
        apply_additions(db, ddl, grant, show)
        check_snapshot(db)
        _retire_legacy_pins(data)
        check_hosts()
        db.execute(
            "UPDATE batten_guard.local_release SET digest = %s, tables_digest = %s",
            (command.digest, deployment),
        )


def _retire_legacy_pins(data: Path) -> None:
    # Invalidate legacy --readmit first. The old release pin is already durable
    # in PostgreSQL, so a crash during either rename leaves a valid DB pin.
    for name in ("tables.sha256", "prepared.sha256"):
        installed = data / name
        if installed.read_text() == _DATABASE_PIN:
            continue
        pending = installed.with_suffix(".sha256.new")
        with pending.open("w") as file:
            file.write(_DATABASE_PIN)
            file.flush()
            os.fsync(file.fileno())
        pending.replace(installed)
    if os.name == "posix":
        directory = os.open(data, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def _check_hosts(server: PostgresServer) -> None:
    if any(
        pid != os.getpid() and process_is_running(pid)
        for pid in server.global_process_id_list.get()
    ):
        raise ValueError("the local store is in use; stop the host before re-admission")


class AdmittedPostgres(GuardedPostgres):
    """Hold a shared store lock while a bundled worker serves its admitted release."""

    _local_lifetime: ExitStack | None = None

    async def readmit(self, *, ddl: Sequence[str]) -> None:
        if not ddl:
            raise ValueError("an approved PostgreSQL installation plan is required")
        await settled(lambda: self._readmit(ddl))

    def _existing_server(self) -> PostgresServer:
        if (
            not (self.data / "prepared.sha256").is_file()
            or not (self.data / "pgdata" / "PG_VERSION").is_file()
        ):
            raise ValueError("explicit prepared initialization required; use --init")
        return get_server(self.data / "pgdata", cleanup_mode="stop")

    def _readmit(self, ddl: Sequence[str]) -> None:
        try:
            with (
                self._existing_server() as server,
                psycopg.connect(server.get_uri(), autocommit=True) as db,
            ):
                readmit(
                    db,
                    self.data,
                    self.command,
                    ddl,
                    self._grant_mutations,
                    self._verify_profile,
                    self._check_snapshot,
                    lambda: _check_hosts(server),
                )
        except psycopg.Error as error:
            raise ValueError(
                f"local re-admission refused ({type(error).__name__})"
            ) from None

    def _verify_profile(self, db: psycopg.Connection[Any]) -> None:
        """Check the worker-specific store structures before changing the release."""

    def _check_snapshot(self, db: psycopg.Connection[Any]) -> None:
        """Check the incoming worker can still read the store before committing."""

    def _prepare(self) -> None:
        if self._local_lifetime is not None:
            return
        with ExitStack() as lifetime:
            server = lifetime.enter_context(self._existing_server())
            uri = server.get_uri()
            db = lifetime.enter_context(psycopg.connect(uri, autocommit=True))
            lock(db, shared=True)
            check(db, self.data, self.command.digest)
            self._verify_profile(db)
            self._uri = uri
            self._local_lifetime = lifetime.pop_all()

    async def aclose(self) -> None:
        if self._local_lifetime is not None:
            await settled(self._local_lifetime.close)
            self._local_lifetime = None
