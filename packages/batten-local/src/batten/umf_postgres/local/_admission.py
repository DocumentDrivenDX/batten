"""The bundled worker's database-local release pin and migration lock."""

from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import psycopg
from pgserver.postgres_server import PostgresServer, get_server

from . import settled
from ._additive import apply_additions
from .prepared import GuardedPostgres, tables_digest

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
    digest: str,
    ddl: Sequence[str],
    grant: Callable[[psycopg.Connection[Any]], None],
    verify: Callable[[psycopg.Connection[Any]], None],
) -> None:
    lock(db, shared=False)
    _adopt(db, data)
    deployment = tables_digest(ddl)

    def show(changes: list[str]) -> None:
        print(
            f"Readmit {digest}: {', '.join(changes) or 'tables unchanged'}", flush=True
        )

    def retire_legacy_pin() -> None:
        # The old binary only understands the file. Disable its start before any
        # schema commit, after the old release pin is durable in PostgreSQL.
        installed = data / "prepared.sha256"
        pending = installed.with_suffix(".sha256.new")
        pending.write_text(_DATABASE_PIN)
        pending.replace(installed)

    with db.transaction():
        verify(db)
        if db.execute(
            "SELECT tables_digest FROM batten_guard.local_release"
        ).fetchone() == (deployment,):
            show([])
        else:
            apply_additions(db, ddl, grant, show)
        retire_legacy_pin()
        db.execute(
            "UPDATE batten_guard.local_release SET digest = %s, tables_digest = %s",
            (digest, deployment),
        )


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
                    self.command.digest,
                    ddl,
                    self._grant_mutations,
                    self._verify_profile,
                )
        except psycopg.Error as error:
            raise ValueError(
                f"local re-admission refused ({type(error).__name__})"
            ) from None

    def _verify_profile(self, db: psycopg.Connection[Any]) -> None:
        """Check the worker-specific store structures before changing the release."""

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
