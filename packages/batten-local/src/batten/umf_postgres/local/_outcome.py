from __future__ import annotations

from typing import Any

import psycopg
from batten.contracts import OperationOutcome
from batten.messaging import MessagingError


def result(
    key: str,
    outcome: dict[str, Any],
    phase: str,
    applied: dict[str, Any] | None = None,
) -> OperationOutcome:
    if outcome["ok"] is True:
        return OperationOutcome(
            "succeeded", key, {**outcome, **(applied or {}), "status": phase}
        )
    code = outcome.get("code")
    if outcome["ok"] is not False or not isinstance(code, str):
        raise ValueError("worker did not return a bounded outcome")
    status = "denied" if code in {"FORBIDDEN", "NOT_FOUND"} else "precondition_failed"
    marker = "rejected" if phase == "applied" else phase
    return OperationOutcome(status, key, {**outcome, "status": marker}, code)


def replayed(key: str, receipt: dict[str, Any]) -> OperationOutcome:
    return result(
        key,
        receipt["outcome"],
        "recovered",
        {
            "effects": receipt["effects"],
            "messages": receipt.get("messages", []),
            **({"step": receipt["step"]} if "step" in receipt else {}),
        },
    )


FAILURES = (
    ValueError,
    KeyError,
    OSError,
    RecursionError,
    MessagingError,
    psycopg.Error,
)
_TRANSIENT = (
    psycopg.errors.SerializationFailure,
    psycopg.errors.DeadlockDetected,
    psycopg.errors.LockNotAvailable,
    psycopg.errors.QueryCanceled,
)


def _bad_reply(error: Exception) -> bool:
    if isinstance(error, psycopg.ProgrammingError) and error.sqlstate is None:
        return True
    return isinstance(
        error,
        (
            ValueError,
            KeyError,
            RecursionError,
            psycopg.errors.IntegrityError,
            psycopg.errors.DataError,
        ),
    )


def refused(
    error: Exception, key: str, *, multi: bool, read: bool, committing: bool
) -> OperationOutcome:
    if isinstance(
        error, psycopg.errors.ForeignKeyViolation | psycopg.errors.UniqueViolation
    ):
        code = (
            "FOREIGN_KEY"
            if isinstance(error, psycopg.errors.ForeignKeyViolation)
            else "DUPLICATE_KEY"
        )
        return OperationOutcome("precondition_failed", key, {}, code)
    if isinstance(error, MessagingError):
        if multi and error.code == "limit_exceeded":
            return OperationOutcome("unavailable", key, {}, "backpressure")
        return OperationOutcome(
            "unavailable" if multi else "invalid",
            key,
            {},
            ("effects_rejected" if multi else error.code),
        )
    if isinstance(
        error, (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected)
    ):
        return OperationOutcome(
            "unavailable", key, {}, "backpressure" if multi else "serialization_failure"
        )
    if read or (multi and not committing):
        code = "provider_unconfirmed"
        if multi and isinstance(error, _TRANSIENT):
            code = "backpressure"
        elif multi and _bad_reply(error):
            code = "effects_rejected"
        return OperationOutcome("unavailable", key, {}, code)
    return OperationOutcome("uncertain", key, {}, "provider_unconfirmed")
