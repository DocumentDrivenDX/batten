"""Pruning of expired action receipts."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import psycopg
from batten.contracts import OperationCall, OperationOutcome
from batten.umf_postgres.hosted import connect_once
from psycopg import sql

from ._instant import parse_instant


def prune_sync(
    uri: str, lock_wait_ms: int, cutoff: Callable[[psycopg.Connection[Any]], datetime]
) -> int:
    """Delete receipts older than `cutoff`, advancing the horizon in the same transaction
    that holds the action lock. The wait for the lock is bounded."""
    with connect_once(uri, connect_timeout=5) as connection:
        connection.execute(
            sql.SQL("SET LOCAL statement_timeout = {}").format(
                sql.Literal(int(lock_wait_ms))
            )
        )
        connection.execute("SELECT pg_advisory_xact_lock(170086)")
        limit = cutoff(connection)
        connection.execute(
            "UPDATE batten_guard.receipt_horizon SET horizon = GREATEST(horizon, %s)",
            (limit,),
        )
        removed = connection.execute(
            "DELETE FROM batten_guard.receipts WHERE issued_at < %s", (limit,)
        )
        return removed.rowcount


def capabilities(
    multi: bool, emits: bool, retention: timedelta, future_skew: timedelta
) -> dict[str, Any]:
    """What an executor guarantees (`umf.actions.tx/2`, CONTRACT-911), for admission.

    Actions run in one `SERIALIZABLE` transaction under a global advisory lock. The worker
    starts from a snapshot, selector effects are evaluated in the database at their
    position, and predicate reads are protected by serializable isolation.

    A profile `/1` worker (not `multi`) applies one change per action with none of `tx/2`'s
    `issued_at`, retention or stepping, so it names no UMF protocol or profile."""
    if not multi:
        return {
            "protocol": None,
            "isolation": "serializable",
            "evaluation": "external-snapshot",
            "profiles": [],
            "supports_step": False,
        }
    return {
        "protocol": "umf.actions.tx/2",
        "isolation": "serializable",
        "evaluation": "external-snapshot",
        "predicate_protection": "predicate",
        "profiles": [
            "umf.actions.tx/2",
            "umf.actions.sets/1",
            *(["umf.actions.emit/1"] if emits else []),
        ],
        "retention_ms": int(retention.total_seconds() * 1000),
        "future_skew_ms": int(future_skew.total_seconds() * 1000),
        "supports_step": multi,
    }


def admit_issued(
    connection: psycopg.Connection[Any],
    call: OperationCall,
    now: datetime,
    retention: timedelta,
    future_skew: timedelta,
) -> OperationOutcome | None:
    """Refuse a missing, malformed, future or expired `issued_at` before any receipt is read."""
    key = call.key or ""
    issued = parse_instant(call.issued_at or "")
    if issued is None or issued > now + future_skew:
        return OperationOutcome("invalid", key, {}, "invalid")
    row = connection.execute(
        "SELECT horizon FROM batten_guard.receipt_horizon"
    ).fetchone()
    floor = now - retention
    if row is not None and row[0] > floor:
        floor = row[0]
    if issued < floor:
        return OperationOutcome("invalid", key, {}, "receipt_expired")
    return None
