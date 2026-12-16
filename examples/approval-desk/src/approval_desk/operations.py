"""Approval business behavior through a public table port, never a native client."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import cast

from batten.contracts import (
    ExecutionScope,
    Operation,
    OperationCall,
    OperationOutcome,
    Resource,
    SelectedKey,
    Selection,
)
from batten.tables import TablePort

RECORD = ("approval", "Request")
# 240-character titles at four UTF-8 bytes, plus one continuation, fit in 16384.
PAGE_SIZE = 13
OPERATIONS = {
    "list": "list_requests",
    "get": "get_request",
    "locate": "get_request",
    "submit": "submit_request",
    "edit": "edit_request",
    "decide": "decide_request",
}
# The same declaration for every host: the local one takes it as it is, and the Databricks
# preparation writes it into the bundle.
QUERIES = {"list", "get", "locate"}
DECLARED = tuple(
    Operation(
        name,
        name not in QUERIES,
        {"list": ("connection",), "get": ("get_many",)}.get(name, ()),
        resource=Resource("request", "id", "decide") if name == "decide" else None,
    )
    for name in OPERATIONS
)
# Who may decide a request is data: rows of the `entitlements` record. The model seeds one,
# which lets the reviewers decide every request.
ENTITLEMENTS: dict[str, object] = {
    "kinds": [{"id": "request", "resolve": "locate"}],
    "actions": ["decide"],
}
REQUIRED: dict[str, set[str]] = {
    "list": set(),
    "get": {"id"},
    "locate": {"id"},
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
        if name == "title" and _controls(text):
            raise ValueError("invalid input")
        data[name] = text
    if call.operation == "decide" and data["decision"] not in {"approved", "rejected"}:
        raise ValueError("invalid decision")
    return data, wrapped


def parameters(call: OperationCall) -> tuple[dict[str, object], dict[str, str], bool]:
    data, wrapped = read_inputs(call)
    mutation = call.operation not in QUERIES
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
            mutation=call.operation not in QUERIES,
            cursor=call.cursor if call.operation == "list" else None,
            size=page_size if call.operation == "list" else None,
        )
        if "error" in native:
            status, public = native_status(object_value(native["error"]).get("code"))
            return OperationOutcome(status, invocation, {}, public)
        table = object_value(native["table"])
        if call.operation == "locate":
            return located(rows(table["rows"], self.subjects), invocation)
        if call.operation in QUERIES:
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
        if selection.after is not None and _bad_cursor(selection.after):
            return OperationOutcome("invalid", call.key or "", {}, "invalid")
        loaded = await self._load(call, selection.after, _limit(selection.first))
        if isinstance(loaded, OperationOutcome):
            return loaded
        rows, token = loaded
        return _page(call, selection, rows, token if rows else None)

    async def _load(
        self, call: OperationCall, cursor: str | None, size: int
    ) -> OperationOutcome | tuple[list[dict[str, str]], str | None]:
        outcome = await self.invoke(replace(call, cursor=cursor), size)
        if outcome.status != "succeeded":
            return outcome
        listed = cast(list[dict[str, str]], outcome.result["rows"])
        return listed, _token(outcome.result.get("cursor"))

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


def located(found: list[dict[str, str]], invocation: str) -> OperationOutcome:
    """The id of a request the caller can read, which the host asks for before `decide`."""
    if not found:
        return OperationOutcome("not_found", invocation, {}, "not_found")
    return OperationOutcome("succeeded", invocation, {"id": found[0]["id"]})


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


def _controls(text: str) -> bool:
    return any(
        ord(character) < 32 or 127 <= ord(character) <= 159 for character in text
    )


def _limit(first: object) -> int:
    if type(first) is not int:
        return 0
    return min(max(first, 0), PAGE_SIZE)


def _bad_cursor(value: object) -> bool:
    if type(value) is not str or not value:
        return True
    return any(not character.isascii() and character.isdigit() for character in value)


def _token(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _page(
    call: OperationCall,
    selection: Selection,
    rows: list[dict[str, str]],
    token: str | None,
) -> OperationOutcome:
    last = len(rows) - 1
    edges = [
        {
            "cursor": token if token is not None and index == last else row["id"],
            "node": selected_node(selection.fields, row),
        }
        for index, row in enumerate(rows)
    ]
    return OperationOutcome(
        "succeeded",
        call.key or "",
        {
            "version": "batten.selected-result/1",
            "kind": "connection",
            "edges": edges,
            "hasNextPage": token is not None,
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
