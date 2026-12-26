from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from batten.umf_postgres.hosted import HostedConnection
from psycopg import sql

from ._deployment import Deployment
from ._relational import DataBinding

SCHEMA = "batten_installation"
LEDGER = "default"
UNMARKED = "installation_unmarked"
MISMATCH = "installation_mismatch"
LOCK_NAME = "batten_installation"

DDL = (
    f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.marker (
        singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
        installation uuid NOT NULL DEFAULT gen_random_uuid(),
        resource text NOT NULL,
        database text NOT NULL,
        store_schema text NOT NULL,
        ledger text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )""",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.releases (
        application text NOT NULL,
        revision text NOT NULL,
        environment_sha256 text NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT now(),
        recorded_by text NOT NULL DEFAULT current_user,
        PRIMARY KEY (application, revision, environment_sha256)
    )""",
)


class Mode(Enum):
    CHECK = "check"
    RELEASE = "release"
    INSTALL = "install"


class InstallationError(ValueError):
    def __init__(self, code: str, field: str = "") -> None:
        self.code, self.field = code, field
        super().__init__(f"{code}: {field}" if field else code)


@dataclass(frozen=True)
class Session:
    admitted: Deployment
    connection: HostedConnection
    mode: Mode = Mode.CHECK
    schema: str | None = None
    ledger: str | None = None


def _store_schema(admitted: Deployment) -> str:
    plan = admitted.stores
    return "" if plan is None else plan.schema


def _marker(db: Any) -> dict[str, str] | None:
    (present,) = db.execute(f"SELECT to_regclass('{SCHEMA}.marker')").fetchone()
    if present is None:
        return None
    found = db.execute(
        f"SELECT resource, database, store_schema, ledger FROM {SCHEMA}.marker"
    ).fetchone()
    if found is None:
        return None
    return dict(zip(("resource", "database", "store_schema", "ledger"), found))


def _expected(db: Any, session: Session) -> dict[str, str]:
    (database,) = db.execute("SELECT current_database()").fetchone()
    return {
        "resource": session.admitted.resource,
        "database": database,
        "store_schema": session.schema
        if session.schema is not None
        else _store_schema(session.admitted),
        "ledger": session.ledger if session.ledger is not None else LEDGER,
    }


def _compare(found: dict[str, str], wanted: dict[str, str], *, ledger: bool) -> None:
    for field in ("resource", "database", "store_schema", "ledger"):
        if field == "ledger" and not ledger:
            continue
        if found[field] != wanted[field]:
            raise InstallationError(MISMATCH, field)


def _recorded(db: Any, admitted: Deployment) -> bool:
    return (
        db.execute(
            f"SELECT 1 FROM {SCHEMA}.releases "
            "WHERE application = %s AND revision = %s AND environment_sha256 = %s",
            (
                admitted.artifact.id,
                admitted.artifact.digest,
                admitted.environment_sha256,
            ),
        ).fetchone()
        is not None
    )


def check_installation(session: Session) -> None:
    admitted = session.admitted
    with session.connection.connect() as db:
        if session.mode is Mode.INSTALL:
            db.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (LOCK_NAME,))
            wanted = _expected(db, session)
            wanted["ledger"] = LEDGER
            found = _marker(db)
            if found is None:
                for statement in DDL:
                    db.execute(statement)
                db.execute(
                    f"INSERT INTO {SCHEMA}.marker "
                    "(resource, database, store_schema, ledger) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                    tuple(
                        wanted[f]
                        for f in ("resource", "database", "store_schema", "ledger")
                    ),
                )
                return
            _compare(found, wanted, ledger=True)
            return
        found = _marker(db)
        if found is None:
            raise InstallationError(UNMARKED)
        _compare(found, _expected(db, session), ledger=session.ledger is not None)
        if session.mode is Mode.RELEASE and not _recorded(db, admitted):
            raise InstallationError(MISMATCH, "release")


def record_release(session: Session, readers: Sequence[str] = ()) -> None:
    admitted = session.admitted
    with session.connection.connect() as db:
        db.execute(
            f"INSERT INTO {SCHEMA}.releases (application, revision, environment_sha256) "
            "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            (
                admitted.artifact.id,
                admitted.artifact.digest,
                admitted.environment_sha256,
            ),
        )
        for role in readers:
            if db.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)
            ).fetchone():
                name = sql.Identifier(role)
                db.execute(
                    sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                        sql.Identifier(SCHEMA), name
                    )
                )
                db.execute(
                    sql.SQL("GRANT SELECT ON {}, {} TO {}").format(
                        sql.Identifier(SCHEMA, "marker"),
                        sql.Identifier(SCHEMA, "releases"),
                        name,
                    )
                )


def operator_session(
    bundle: Path,
    deployment: Path,
    admit: Callable[[Path, Path], Deployment],
    connect: Callable[[Deployment], HostedConnection],
    mode: Mode = Mode.RELEASE,
    *,
    schema: str | None = None,
    ledger: str | None = None,
) -> Session:
    admitted = admit(bundle, deployment)
    session = Session(admitted, connect(admitted), mode, schema, ledger)
    check_installation(session)
    return session


def provisioning_session(
    admitted: Deployment,
    documents: Any,
    mode: Mode,
    connect: Callable[[DataBinding], HostedConnection],
) -> Session:
    return operator_session(
        documents.bundle,
        documents.deployment,
        lambda *_: admitted,
        lambda found: connect(found.data),
        mode,
    )
