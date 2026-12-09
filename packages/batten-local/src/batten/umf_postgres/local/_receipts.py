"""Pruning of expired action receipts."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import psycopg


def prune_sync(
    uri: str, lock_wait_ms: int, cutoff: Callable[[psycopg.Connection[Any]], datetime]
) -> int:
    """Delete receipts older than `cutoff`, advancing the horizon in the same transaction
    that holds the action lock. The wait for the lock is bounded."""
    with psycopg.connect(uri, connect_timeout=5) as connection:
        connection.execute(f"SET LOCAL statement_timeout = {int(lock_wait_ms)}")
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
