"""Approval business behavior through a public table port, never a native client."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import cast

from batten.contracts import (
    ExecutionScope,
    OperationCall,
    OperationOutcome,
    SelectedKey,
    Selection,
)
from batten.tables import TablePort

RECORD = ("approval", "Request")
_CURSOR = "batten.approval.cursor/1|"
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


def graphql_call(call: OperationCall) -> bool:
    """`{string: ...}` is the GraphQL transport, not every scoped call."""
    scope = call.scope
    return (
        scope is not None
        and scope.api_digest is not None
        and scope.consistency == "request-snapshot-1"
    )


def literal(value: object, graphql: bool) -> str:
    """Plain strings are the HTTP contract. GraphQL may send `{string: ...}`."""
    if isinstance(value, str):
        return value
    if (
        graphql
        and isinstance(value, Mapping)
        and set(value) == {"string"}
        and isinstance(value["string"], str)
    ):
        return value["string"]
    raise ValueError("invalid input")


def read_inputs(call: OperationCall) -> tuple[dict[str, str], bool]:
    if call.operation not in REQUIRED or set(call.inputs) != REQUIRED[call.operation]:
        raise ValueError("undeclared operation or inputs")
    graphql = graphql_call(call)
    wrapped = bool(call.inputs) and all(
        not isinstance(value, str) for value in call.inputs.values()
    )
    if wrapped and not graphql:
        raise ValueError("invalid input")
    data: dict[str, str] = {}
    for name, value in call.inputs.items():
        text = literal(value, graphql).strip()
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
        data["expected_revision"] = literal(call.inputs["revision"], graphql_call(call))
    if call.operation == "decide":
        data["state"] = data.pop("decision")
    return {name: {"string": value} for name, value in data.items()}, data, wrapped


class ApprovalOperations:
    def __init__(self, tables: TablePort, subjects: Mapping[str, str]):
        self.tables, self.subjects = tables, subjects

    def capabilities(self) -> Mapping[str, str]:
        return {"read.consistency": "request-snapshot-1"}

    @asynccontextmanager
    async def open_request(self, scope: ExecutionScope) -> AsyncGenerator[None]:
        if scope.consistency not in {None, "request-snapshot-1"}:
            raise ValueError("unsupported request consistency")
        yield

    async def prepare(self) -> None:
        await self.tables.prepare()

    async def aclose(self) -> None:
        await self.tables.aclose()

    async def invoke(
        self, call: OperationCall, page_size: int | None = None
    ) -> OperationOutcome:
        invocation = call.key or ""
        try:
            inputs, data, wrapped = parameters(call)
        except ValueError:
            return OperationOutcome("invalid", invocation, {}, "invalid")
        native = await self.tables.execute(
            call.actor,
            OPERATIONS[call.operation],
            inputs,
            key=call.key,
            phase=call.phase,
            mutation=call.operation not in {"list", "get"},
            cursor=call.cursor if call.operation == "list" else None,
            size=page_size if call.operation == "list" else None,
        )
        if "error" in native:
            status, public = native_status(object_value(native["error"]).get("code"))
            return OperationOutcome(status, invocation, {}, public)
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
        limit = _limit(selection.first)
        parsed = _cursor_parts(selection.after) if selection.after else None
        if selection.after and parsed is None:
            return await self._native_page(call, selection, selection.after, limit)
        if parsed is None:
            return await self._native_page(call, selection, None, limit)
        origin, page_size, index, row_id = parsed
        loaded = await self._load(call, origin, page_size)
        if isinstance(loaded, OperationOutcome):
            return loaded
        rows, token = loaded
        if index >= len(rows) or rows[index]["id"] != row_id:
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        taken = await self._take(
            call, origin, index + 1, page_size, rows[index + 1 :], token, limit
        )
        if isinstance(taken, OperationOutcome):
            return taken
        return _page(call, selection, taken)

    async def _native_page(
        self,
        call: OperationCall,
        selection: Selection,
        cursor: str | None,
        limit: int,
    ) -> OperationOutcome:
        loaded = await self._load(call, cursor, limit)
        if isinstance(loaded, OperationOutcome):
            return loaded
        rows, token = loaded
        taken = await self._take(call, cursor, 0, limit, rows, token, limit)
        if isinstance(taken, OperationOutcome):
            return taken
        return _page(call, selection, taken)

    async def _load(
        self, call: OperationCall, cursor: str | None, size: int
    ) -> OperationOutcome | tuple[list[dict[str, str]], str | None]:
        outcome = await self.invoke(replace(call, cursor=cursor), size)
        if outcome.status != "succeeded":
            return outcome
        listed = cast(list[dict[str, str]], outcome.result["rows"])
        return listed, _token(outcome.result.get("cursor"))

    async def _take(
        self,
        call: OperationCall,
        origin: str | None,
        start: int,
        page_size: int,
        rows: list[dict[str, str]],
        token: str | None,
        count: int,
    ) -> OperationOutcome | tuple[list[tuple[dict[str, str], str]], bool]:
        taken: list[tuple[dict[str, str], str]] = []
        while len(taken) < count:
            for offset, row in enumerate(rows):
                taken.append((
                    row,
                    _cursor(origin, page_size, start + offset, row["id"]),
                ))
                if len(taken) == count:
                    more = offset + 1 < len(rows) or token is not None
                    return taken, more
            if token is None:
                return taken, False
            loaded = await self._load(call, token, page_size)
            if isinstance(loaded, OperationOutcome):
                return loaded
            origin, start, rows, token = token, 0, loaded[0], loaded[1]
            if not rows:
                return taken, False
        return taken, False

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


def native_status(code: object) -> tuple[str, str]:
    statuses = {
        "DENIED": "denied",
        "INVALID": "invalid",
        "INVALID_CURSOR": "invalid",
        "PRECONDITION_FAILED": "precondition_failed",
        "WRITE_OUTCOME_UNKNOWN": "uncertain",
        "CONFLICT": "precondition_failed",
    }
    name = str(code)
    if name not in statuses:
        return "unavailable", "provider_unavailable"
    public = "invalid" if name == "INVALID_CURSOR" else name
    return statuses[name], public


def _limit(first: object) -> int:
    if type(first) is not int:
        return 0
    return min(max(first, 0), 50)


def _token(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _cursor(origin: str | None, size: int, index: int, row_id: str) -> str:
    return f"{_CURSOR}{size}|{index}|{len(row_id)}|{row_id}|{origin or ''}"


def _cursor_parts(value: str) -> tuple[str | None, int, int, str] | None:
    body = value.removeprefix(_CURSOR)
    size_text, mark, rest = body.partition("|")
    index_text, mark_index, rest = rest.partition("|")
    length_text, mark_length, rest = rest.partition("|")
    numbers = _cursor_numbers(size_text, index_text, length_text)
    if body == value or not (mark and mark_index and mark_length) or numbers is None:
        return None
    size, index, length = numbers
    if len(rest) <= length or rest[length] != "|":
        return None
    origin = rest[length + 1 :]
    return (origin or None, size, index, rest[:length])


def _cursor_numbers(
    size_text: str, index_text: str, length_text: str
) -> tuple[int, int, int] | None:
    texts = (size_text, index_text, length_text)
    if any(not item.isdigit() or len(item) > 2 for item in texts):
        return None
    size, index, length = int(size_text), int(index_text), int(length_text)
    if not 1 <= size <= 50 or not 0 <= index < size:
        return None
    return size, index, length


def _page(
    call: OperationCall,
    selection: Selection,
    taken: tuple[list[tuple[dict[str, str], str]], bool],
) -> OperationOutcome:
    rows, more = taken
    edges = [
        {"cursor": cursor, "node": selected_node(selection.fields, row)}
        for row, cursor in rows
    ]
    return OperationOutcome(
        "succeeded",
        call.key or "",
        {
            "version": "batten.selected-result/1",
            "kind": "connection",
            "edges": edges,
            "hasNextPage": more,
            "hasPreviousPage": False,
        },
    )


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
