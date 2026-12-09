"""Outcomes of an action and of a retained receipt."""

from __future__ import annotations

from typing import Any

from batten.contracts import OperationOutcome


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
    """The original outcome of a `/2` receipt, with its effects, messages and step."""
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
