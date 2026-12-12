"""Approval business behavior through a public table port, never a native client."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import cast

from batten.contracts import (
    Actor,
    ExecutionScope,
    OperationCall,
    OperationOutcome,
    SelectedKey,
    Selection,
)
from batten.tables import TablePort

RECORD = ("approval", "Request")
OPERATIONS = {
    "list": "list_requests",
    "get": "get_request",
    "submit": "submit_request",
    "edit": "edit_request",
    "decide": "decide_request",
}
REQUIRED: dict[str, set[str]] = {
    "list": set(),
    "get": {"id"},
    "submit": {"title"},
    "edit": {"id", "title", "revision"},
    "decide": {"id", "revision", "decision"},
}


def object_value(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("unexpected native outcome shape")
    return cast(dict[str, object], value)


def rows(value: object, subjects: Mapping[str, str]) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("unexpected native row shape")
    result: list[dict[str, str]] = []
    for item in cast(list[object], value):
        row = object_value(item)
        expected = {"id", "owner", "title", "state", "revision", "decided_by"}
        if set(row) != expected or any(not isinstance(v, str) for v in row.values()):
            raise ValueError("unexpected native record shape")
        record = cast(dict[str, str], dict(row))
        for field in ("owner", "decided_by"):
            if record[field] and record[field] not in subjects:
                raise ValueError("unknown native principal")
            record[field] = subjects.get(record[field], record[field])
        result.append(record)
    return result


def literal(value: object, scoped: bool) -> str:
    """Plain strings are the HTTP contract. A scoped call may send `{string: ...}`."""
    if isinstance(value, str):
        return value
    if (
        scoped
        and isinstance(value, Mapping)
        and set(value) == {"string"}
        and isinstance(value["string"], str)
    ):
        return value["string"]
    raise ValueError("invalid input")


def read_inputs(call: OperationCall) -> tuple[dict[str, str], bool]:
    if call.operation not in REQUIRED or set(call.inputs) != REQUIRED[call.operation]:
        raise ValueError("undeclared operation or inputs")
    scoped = call.scope is not None
    wrapped = bool(call.inputs) and all(
        not isinstance(value, str) for value in call.inputs.values()
    )
    if wrapped and not scoped:
        raise ValueError("invalid input")
    data: dict[str, str] = {}
    for name, value in call.inputs.items():
        text = literal(value, scoped).strip()
        if not text or len(text) > (240 if name == "title" else 64):
            raise ValueError("invalid input")
        data[name] = text
    if call.operation == "decide" and data["decision"] not in {"approved", "rejected"}:
        raise ValueError("invalid decision")
    return data, wrapped


def parameters(call: OperationCall) -> tuple[dict[str, object], dict[str, str], bool]:
    data, wrapped = read_inputs(call)
    mutation = call.operation not in {"list", "get"}
    if call.phase not in {"invoke", "observe"} or (
        call.phase == "observe" and not mutation
    ):
        raise ValueError("invalid phase")
    if mutation and call.key is None:
        raise ValueError("original invocation key required")
    if mutation:
        data["revision"] = uuid.uuid5(
            uuid.NAMESPACE_URL, "batten.approval.revision/" + str(call.key)
        ).hex
    if call.operation == "submit":
        data["id"] = uuid.uuid5(
            uuid.NAMESPACE_URL, "batten.approval.request/" + str(call.key)
        ).hex
    if call.operation in {"edit", "decide"}:
        data["expected_revision"] = literal(
            call.inputs["revision"], call.scope is not None
        )
    if call.operation == "decide":
        data["state"] = data.pop("decision")
    return {name: {"string": value} for name, value in data.items()}, data, wrapped


class ApprovalOperations:
    def __init__(self, tables: TablePort, subjects: Mapping[str, str]):
        self.tables, self.subjects = tables, subjects
        self._locks: dict[str, asyncio.Lock] = {}
        self._views: dict[str, list[dict[str, str]]] = {}

    def capabilities(self) -> Mapping[str, str]:
        return {"read.consistency": "request-snapshot-1"}

    @asynccontextmanager
    async def open_request(self, scope: ExecutionScope) -> AsyncGenerator[None]:
        if scope.consistency not in {None, "request-snapshot-1"}:
            raise ValueError("unsupported request consistency")
        if scope.consistency != "request-snapshot-1":
            yield
            return
        self._locks[scope.lease_id] = asyncio.Lock()
        try:
            yield
        finally:
            self._locks.pop(scope.lease_id, None)
            self._views.pop(scope.lease_id, None)

    async def prepare(self) -> None:
        await self.tables.prepare()

    async def aclose(self) -> None:
        await self.tables.aclose()

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        invocation = call.key or ""
        try:
            inputs, data, wrapped = parameters(call)
        except ValueError:
            return OperationOutcome("invalid", invocation, {}, "invalid")
        if call.operation in {"list", "get"}:
            view = await self._snapshot(call)
            if view is not None:
                shown = view
                if call.operation == "get":
                    shown = [row for row in view if row["id"] == data["id"]]
                return OperationOutcome(
                    "succeeded",
                    invocation,
                    {"rows": [dict(row) for row in shown], "cursor": None},
                )
        native = await self.tables.execute(
            call.actor,
            OPERATIONS[call.operation],
            inputs,
            key=call.key,
            phase=call.phase,
            mutation=call.operation not in {"list", "get"},
        )
        if "error" in native:
            code = object_value(native["error"]).get("code")
            statuses = {
                "DENIED": "denied",
                "INVALID": "invalid",
                "PRECONDITION_FAILED": "precondition_failed",
                "WRITE_OUTCOME_UNKNOWN": "uncertain",
                "CONFLICT": "precondition_failed",
            }
            return OperationOutcome(
                statuses.get(str(code), "unavailable"),
                invocation,
                {},
                str(code) if code in statuses else "provider_unavailable",
            )
        table = object_value(native["table"])
        if call.operation in {"list", "get"}:
            return OperationOutcome(
                "succeeded",
                invocation,
                {
                    "rows": rows(table["rows"], self.subjects),
                    "cursor": table.get("cursor"),
                },
            )
        return self._mutation(table, invocation, data, wrapped)

    async def _snapshot(self, call: OperationCall) -> list[dict[str, str]] | None:
        scope = call.scope
        if scope is None:
            return None
        lock = self._locks.get(scope.lease_id)
        if lock is None:
            return None
        async with lock:
            cached = self._views.get(scope.lease_id)
            if cached is None:
                cached = await self._load_rows(call.actor)
                self._views[scope.lease_id] = cached
            return cached

    async def _load_rows(self, actor: Actor) -> list[dict[str, str]]:
        native = await self.tables.execute(
            actor,
            OPERATIONS["list"],
            {},
            key=None,
            phase="invoke",
            mutation=False,
        )
        if "error" in native:
            raise ValueError("snapshot unavailable")
        table = object_value(native["table"])
        return rows(table["rows"], self.subjects)

    async def invoke_selected(
        self, call: OperationCall, selection: Selection
    ) -> OperationOutcome:
        if selection.kind == "get_many":
            return await self._get_many(call, selection)
        if selection.kind == "connection":
            return await self._connection(call, selection)
        return OperationOutcome("invalid", call.key or "", {}, "invalid")

    async def _get_many(
        self, call: OperationCall, selection: Selection
    ) -> OperationOutcome:
        items: list[object] = []
        for key in selection.keys:
            outcome = await self.invoke(replace(call, inputs={"id": component(key)}))
            if outcome.status != "succeeded":
                return outcome
            found = cast(list[dict[str, str]], outcome.result["rows"])
            items.append(
                None if not found else selected_node(selection.fields, found[0])
            )
        return OperationOutcome(
            "succeeded",
            call.key or "",
            {"version": "batten.selected-result/1", "kind": "get_many", "items": items},
        )

    async def _connection(
        self, call: OperationCall, selection: Selection
    ) -> OperationOutcome:
        outcome = await self.invoke(call)
        if outcome.status != "succeeded":
            return outcome
        listed = cast(list[dict[str, str]], outcome.result["rows"])
        start = _start(listed, selection.after)
        if start is None:
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        first = selection.first if type(selection.first) is int else 0
        page = listed[start : start + first]
        edges = [
            {"cursor": row["id"], "node": selected_node(selection.fields, row)}
            for row in page
        ]
        return OperationOutcome(
            "succeeded",
            call.key or "",
            {
                "version": "batten.selected-result/1",
                "kind": "connection",
                "edges": edges,
                "hasNextPage": start + first < len(listed),
                "hasPreviousPage": False,
            },
        )

    def _mutation(
        self,
        table: Mapping[str, object],
        invocation: str,
        data: Mapping[str, str],
        wrapped: bool,
    ) -> OperationOutcome:
        status = table.get("status")
        if (
            status not in {"applied", "recovered"}
            or table.get("durability") != "committed"
        ):
            return OperationOutcome(
                "uncertain", invocation, {}, "original_outcome_unconfirmed"
            )
        receipt = object_value(table["receipt"])
        effects = cast(list[object], receipt["effects"])
        count = object_value(effects[0]).get("integerToken")
        if count == "0":
            return OperationOutcome(
                "precondition_failed", invocation, {}, "stale_or_denied"
            )
        if count != "1":
            return OperationOutcome(
                "unavailable", invocation, {}, "unexpected_effect_count"
            )
        if not wrapped:
            return OperationOutcome(
                "succeeded",
                invocation,
                {"recovered": status == "recovered", "durability": "committed"},
            )
        return OperationOutcome(
            "succeeded", invocation, command_body(status, invocation, data["id"])
        )


def component(key: SelectedKey) -> str:
    item = key.components[0]
    value = item.get("string") if isinstance(item, Mapping) else None
    if type(value) is not str:
        raise ValueError("invalid input")
    return value


def selected_node(
    fields: tuple[tuple[str, str], ...], row: Mapping[str, str]
) -> dict[str, object]:
    return {
        "key": {
            "record": [RECORD[0], RECORD[1]],
            "keyId": "primary",
            "components": [{"string": row["id"]}],
        },
        "fields": [
            {"field": [module, element], "value": {"string": row[element]}}
            for module, element in fields
        ],
    }


def _start(rows: list[dict[str, str]], after: str | None) -> int | None:
    if not after:
        return 0
    ids = [row["id"] for row in rows]
    if after not in ids:
        return None
    return ids.index(after) + 1


def command_body(status: object, invocation: str, request_id: str) -> dict[str, object]:
    return {
        "version": "batten.command-result/1",
        "status": "recovered" if status == "recovered" else "applied",
        "durability": "committed",
        "invocationKey": invocation,
        "affected": [
            {
                "record": [RECORD[0], RECORD[1]],
                "keyId": "primary",
                "components": [{"string": request_id}],
            }
        ],
        "receipt": invocation,
        "code": None,
        "confirmation": None,
    }
