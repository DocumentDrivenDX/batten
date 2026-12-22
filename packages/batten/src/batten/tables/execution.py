"""Expose declared table commands through Batten's host operations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from batten.contracts import Operation, OperationCall, OperationOutcome

from . import TablePort

_REFUSALS = {
    "DENIED": "denied",
    "INVALID": "invalid",
    "INVALID_CURSOR": "invalid",
    "PRECONDITION_FAILED": "precondition_failed",
    "CONFLICT": "precondition_failed",
    "WRITE_OUTCOME_UNKNOWN": "uncertain",
}


class TableExecution:
    """Dispatch admitted operations to a host-selected table provider."""

    def __init__(self, tables: TablePort, operations: tuple[Operation, ...]):
        self.tables = tables
        self.operations = {operation.id: operation for operation in operations}

    async def prepare(self) -> None:
        await self.tables.prepare()

    async def aclose(self) -> None:
        await self.tables.aclose()

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        operation = self.operations[call.operation]
        invocation = call.key or ""
        if (
            call.phase not in {"invoke", "observe"}
            or (operation.mutation and not call.key)
            or (not operation.mutation and call.phase != "invoke")
            or (operation.mutation and call.cursor is not None)
        ):
            return OperationOutcome("invalid", invocation, {}, "invalid")
        response = await self.tables.execute(
            call.actor,
            operation.id,
            call.inputs,
            key=call.key,
            phase=call.phase,
            mutation=operation.mutation,
            cursor=call.cursor,
        )
        error = response.get("error")
        if isinstance(error, dict):
            code = cast(dict[str, object], error).get("code")
            if isinstance(code, str) and code in _REFUSALS:
                return OperationOutcome(_REFUSALS[code], invocation, {}, code)
        table = response.get("table")
        if not isinstance(table, dict) or error is not None:
            return _unconfirmed(operation, invocation)
        result = cast(dict[str, object], table)
        if operation.mutation:
            return _mutation(result, invocation)
        if not isinstance(result.get("rows"), list):
            return _unconfirmed(operation, invocation)
        return OperationOutcome(
            "succeeded",
            invocation,
            {"rows": result["rows"], "cursor": result.get("cursor")},
        )


def _mutation(result: Mapping[str, object], invocation: str) -> OperationOutcome:
    status = result.get("status")
    if status in ("applied", "recovered") and result.get("durability") == "committed":
        if _changed_nothing(result):
            return OperationOutcome("precondition_failed", invocation, {}, "no_row")
        return OperationOutcome("succeeded", invocation, {"status": status})
    if status == "not-observed" and result.get("durability") == "not-observed":
        return OperationOutcome(
            "uncertain", invocation, {"status": status}, "outcome_not_observed"
        )
    return OperationOutcome("uncertain", invocation, {}, "provider_unconfirmed")


def _changed_nothing(result: Mapping[str, object]) -> bool:
    """Whether the receipt counts no row: an update or delete whose row does not match, or
    that the row policy hides, is not a success."""
    receipt = result.get("receipt")
    effects = (
        cast(dict[str, object], receipt).get("effects")
        if isinstance(receipt, dict)
        else None
    )
    return (
        isinstance(effects, list)
        and bool(effects)
        and all(e == {"integerToken": "0"} for e in cast(list[object], effects))
    )


def _unconfirmed(operation: Operation, invocation: str) -> OperationOutcome:
    status = "uncertain" if operation.mutation else "unavailable"
    return OperationOutcome(status, invocation, {}, "provider_unconfirmed")


__all__ = ["TableExecution"]
