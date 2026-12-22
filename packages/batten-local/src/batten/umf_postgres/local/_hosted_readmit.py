"""Re-admission of a prepared release on a hosted database whose tables are unchanged (SD-024).

Everything here runs on the caller's one transaction, as the provisioning identity."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import psycopg
from batten.postgres.messaging import StageTarget
from psycopg import errors, sql

from . import _emit
from .provision import acts_as_batch, grant_runtime, withdraw_batch

LOCK_WAIT_MS = 20_000
READMITTED, WITHDRAWN = "release:readmitted", "release:rights_withdrawn"


class ReadmitRefused(ValueError):
    """A refusal by its code (SD-024 3.3). The transaction it is raised in is rolled back."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class Incoming:
    """What the release to pin needs of the database."""

    digest: str
    tables: str
    statements: tuple[str, ...]
    horizon: bool
    login: str
    entitlements: bool
    outbox: StageTarget | None
    emits: bool
    audit: StageTarget | None


@dataclass(frozen=True)
class Installed:
    """The release an older pin names, read from its approved documents."""

    digest: str
    tables: str
    statements: tuple[str, ...]


def create_pin(db: psycopg.Connection[Any], digest: str, tables: str) -> None:
    db.execute(
        "CREATE TABLE batten_guard.installation"
        " (digest text PRIMARY KEY, tables_digest text)"
    )
    db.execute(
        "INSERT INTO batten_guard.installation VALUES (%s, %s)", (digest, tables)
    )
    db.execute("GRANT SELECT ON batten_guard.installation TO batten_guard_runner")


def hold_writes(db: psycopg.Connection[Any]) -> None:
    """Wait, for a bounded time, until no action is writing. Held to the end of the
    transaction."""
    db.execute(
        sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(LOCK_WAIT_MS))
    )
    try:
        db.execute("SELECT pg_advisory_xact_lock(170086)")
    except errors.QueryCanceled:
        raise ReadmitRefused("busy", "a write held the store's lock") from None


def _pin(db: psycopg.Connection[Any]) -> tuple[str, str | None]:
    if db.execute(
        "SELECT to_regclass('batten_guard.installation') IS NULL"
    ).fetchone() == (True,):
        raise ReadmitRefused("not_provisioned", "the database has no pin")
    db.execute(
        "ALTER TABLE batten_guard.installation ADD COLUMN IF NOT EXISTS tables_digest text"
    )
    rows = db.execute(
        "SELECT digest, tables_digest FROM batten_guard.installation"
    ).fetchall()
    if len(rows) != 1:
        raise ReadmitRefused("not_provisioned", "the database has no single pin")
    return rows[0][0], rows[0][1]


def _differing(old: Sequence[str], new: Sequence[str]) -> str:
    gone = [f"- {' '.join(s.split())[:160]}" for s in old if s not in set(new)]
    come = [f"+ {' '.join(s.split())[:160]}" for s in new if s not in set(old)]
    return "\n".join([*gone, *come]) or "the same statements in another order"


def _check_tables(
    pinned: str, recorded: str | None, new: Incoming, installed: Installed | None
) -> None:
    if installed is not None and installed.digest != pinned:
        raise ReadmitRefused(
            "installed_release_differs", "the release given is not the one pinned"
        )
    if recorded is None:
        if installed is None:
            raise ReadmitRefused(
                "no_table_digest",
                "this pin records no tables; give the installed release and its approved"
                " documents with --installed",
            )
        recorded = installed.tables
    if recorded != new.tables:
        shown = (
            "only a digest of the installed plan is known; --installed shows the statements"
            if installed is None
            else "\n" + _differing(installed.statements, new.statements)
        )
        raise ReadmitRefused("tables_changed", shown)


def _check_receipts(db: psycopg.Connection[Any], horizon: bool) -> None:
    if db.execute(
        "SELECT to_regclass('batten_guard.receipt_horizon') IS NOT NULL"
    ).fetchone() != (horizon,):
        raise ReadmitRefused(
            "receipts_changed", "the installed receipts belong to another profile"
        )


def _linked(db: psycopg.Connection[Any]) -> bool:
    return db.execute(
        "SELECT to_regclass('batten_guard.messaging_installation') IS NOT NULL"
    ).fetchone() == (True,)


def left_over(db: psycopg.Connection[Any], new: Incoming) -> list[str]:
    """Rights outside the install plan that the database gives and the release does not need."""
    return [
        *(
            ["entitlements"]
            if not new.entitlements and acts_as_batch(db, new.login)
            else []
        ),
        *(["outbox"] if not new.emits and _linked(db) else []),
    ]


def _record(
    db: psycopg.Connection[Any], new: Incoming, operation: str, previous: str
) -> None:
    """The audit row, as the owner of the stores schema, in the caller's transaction."""
    if new.audit is None:
        return
    row = db.execute("SELECT current_user").fetchone()
    actor = f"database:{row[0] if row else ''}"
    invocation, status = uuid.uuid4().hex, "succeeded"
    frame = {
        "type": "audit",
        "application": new.audit.scope,
        "actor": actor,
        "operation": operation,
        "invocation": invocation,
        "status": status,
        "mutation": True,
        "at_ns": time.time_ns(),
        "attributes": {"previous": previous, "release": new.digest},
    }
    try:
        with _emit.as_owner(db, new.audit.schema):
            db.execute(
                new.audit.q(
                    "INSERT INTO {s}.audit_events"
                    " (application, actor, operation, invocation, status, mutation, frame)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)"
                ),
                (
                    new.audit.scope,
                    actor,
                    operation,
                    invocation,
                    status,
                    True,
                    json.dumps(frame, separators=(",", ":")),
                ),
            )
    except psycopg.Error as error:
        raise ReadmitRefused(
            "audit_unavailable", f"no audit row ({type(error).__name__})"
        ) from None


def _link(db: psycopg.Connection[Any], new: Incoming) -> None:
    if not new.emits or new.outbox is None:
        return
    try:
        _emit.link(db, new.outbox)
    except (errors.UndefinedTable, errors.InvalidSchemaName):
        raise ReadmitRefused(
            "outbox_missing", "run stores-migrate with this release first"
        ) from None


def readmit(
    db: psycopg.Connection[Any], new: Incoming, installed: Installed | None
) -> dict[str, Any]:
    """Pin `new` on the store. Its rows, receipts and staged messages are not touched."""
    hold_writes(db)
    pinned, recorded = _pin(db)
    same = pinned == new.digest
    _check_receipts(db, new.horizon)
    _check_tables(pinned, recorded, new, installed)
    if not same:
        grant_runtime(db, new.login, entitlements=new.entitlements)
        _link(db, new)
    db.execute(
        "UPDATE batten_guard.installation SET digest = %s, tables_digest = %s",
        (new.digest, new.tables),
    )
    if not same:
        db.execute(
            "CREATE TABLE IF NOT EXISTS batten_guard.installation_history ("
            " seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
            " at timestamptz NOT NULL DEFAULT now(), by text NOT NULL DEFAULT current_user,"
            " previous text NOT NULL, digest text NOT NULL, tables_digest text NOT NULL)"
        )
        db.execute(
            "INSERT INTO batten_guard.installation_history"
            " (previous, digest, tables_digest) VALUES (%s, %s, %s)",
            (pinned, new.digest, new.tables),
        )
        _record(db, new, READMITTED, pinned)
    return {
        "status": "already_admitted" if same else "readmitted",
        "previous": pinned,
        "release": new.digest,
        "tables": new.tables,
        "left_over": left_over(db, new),
    }


def withdraw_rights(db: psycopg.Connection[Any], new: Incoming) -> dict[str, Any]:
    """Take away the rights the pinned release does not need, once it is deployed."""
    hold_writes(db)
    pinned, _ = _pin(db)
    if pinned != new.digest:
        raise ReadmitRefused("not_admitted", "this release is not the one pinned")
    found = left_over(db, new)
    if "entitlements" in found:
        withdraw_batch(db, new.login)
    if "outbox" in found:
        if new.outbox is None:
            raise ReadmitRefused(
                "outbox_missing", "the deployment names no stores schema to unlink"
            )
        _emit.unlink(db, new.outbox)
    if found:
        _record(db, new, WITHDRAWN, pinned)
    return {"status": "withdrawn", "release": pinned, "withdrawn": found}
