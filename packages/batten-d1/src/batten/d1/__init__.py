"""Compiler-free execution of a digest-pinned UMF D1 read artifact."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from batten.contracts import (
    ExecutionScope,
    OperationCall,
    OperationOutcome,
    SelectedCallSpec,
    SelectedKey,
    SelectedRequestError,
    Selection,
)

from ._artifact import D1Artifact, D1Route, _D1BatchPlan, _D1Plan
from ._scope import permits_scope
from ._values import (
    _first_row,
    _joined_call,
    _key_string,
    _node,
    _read_cursor,
    _scalar,
    _validate_fields,
    _write_cursor,
    batch_rows,
)

_VERSION = "umf.d1-read/1"
_MAX_PAGE = 100
_MAX_KEYS = 100


class D1Statement(Protocol):
    def bind(self, *values: object) -> D1Statement: ...
    async def all(self) -> object: ...
    async def first(self, column: str | None = None) -> object: ...


class D1Database(Protocol):
    def prepare(self, sql: str) -> D1Statement: ...
    async def batch(self, statements: Sequence[D1Statement]) -> Sequence[object]: ...


class D1PrimaryBatch(Protocol):
    async def __call__(
        self, statements: Sequence[tuple[str, tuple[object, ...]]]
    ) -> Sequence[object]: ...


@dataclass(frozen=True, slots=True)
class _BoundStatement:
    sql: str
    values: tuple[object, ...] = ()

    def bind(self, *values: object) -> _BoundStatement:
        return _BoundStatement(self.sql, tuple(values))

    async def all(self) -> object:
        raise RuntimeError("D1 statements are executed only in an atomic batch")

    async def first(self, column: str | None = None) -> object:
        raise RuntimeError("D1 statements are executed only in an atomic batch")


class D1BatchAdapter:
    """Adapt Workerd's `primaryBatch([(sql, params), ...])` callback."""

    def __init__(self, primary_batch: D1PrimaryBatch):
        self._primary_batch = primary_batch

    def prepare(self, sql: str) -> _BoundStatement:
        return _BoundStatement(sql)

    async def batch(self, statements: Sequence[D1Statement]) -> Sequence[object]:
        prepared = tuple(
            (item.sql, item.values)
            for item in statements
            if type(item) is _BoundStatement
        )
        if len(prepared) != len(statements):
            raise ValueError("D1 batch statement type differs")
        return await self._primary_batch(prepared)


class GeneratedD1Execution:
    """D1 implementation of Batten's request-scoped selected execution port.

    The owner bind is always taken from the verified Host actor. The artifact's
    fixed guard and the selected data query execute in the same atomic D1 batch.
    """

    def __init__(
        self,
        database: D1Database,
        artifact: D1Artifact,
        routes: Mapping[str, D1Route],
        *,
        joined_routes: Mapping[str, str] | None = None,
        cursor_secret: bytes,
        capability_pins: Mapping[str, str] | None = None,
        identity_codec: str = "lintel.node-id.string-key/1",
    ) -> None:
        if (
            not routes
            or type(cursor_secret) is not bytes
            or len(cursor_secret) < 32
            or any(
                type(operation) is not str
                or not operation
                or type(route) is not D1Route
                or route.record not in artifact.tables
                or not route.key_id
                for operation, route in routes.items()
            )
        ):
            raise ValueError("D1 Host routes or cursor secret differ")
        self._db, self._artifact = database, artifact
        self._routes = MappingProxyType(dict(routes))
        self._cursor_secret = cursor_secret
        joins = dict(joined_routes or {})
        if any(
            type(operation) is not str
            or not operation
            or type(name) is not str
            or name not in artifact.joins
            for operation, name in joins.items()
        ):
            raise ValueError("D1 joined Host routes differ from artifact")
        if set(self._routes) & set(joins):
            raise ValueError("D1 Host routes must be disjoint")
        self._joined_routes = MappingProxyType(joins)
        self._identity_codec = identity_codec
        self._capability_pins = MappingProxyType(dict(capability_pins or {}))
        required = {
            "read.consistency": "request-snapshot-1",
            "read.profile": _VERSION,
            "source.digest": artifact.source_digest,
            "artifact.digest": artifact.digest,
            "binding.digest": artifact.digest,
            "identity.codec": identity_codec,
        }
        if any(
            key in required and required[key] != value
            for key, value in self._capability_pins.items()
        ):
            raise ValueError("D1 selected capability pins differ")
        self._active: dict[str, ExecutionScope] = {}
        self._active_calls: dict[str, int] = {}
        self._plans: dict[str, _D1BatchPlan] = {}

    def capabilities(self) -> Mapping[str, str]:
        if self._capability_pins:
            return self._capability_pins
        capabilities = {
            "read.consistency": "request-snapshot-1",
            "read.profile": _VERSION,
            "source.digest": self._artifact.source_digest,
            "artifact.digest": self._artifact.digest,
            "binding.digest": self._artifact.digest,
            "identity.codec": self._identity_codec,
        }
        if self._joined_routes:
            capabilities["read.joined"] = "statement-1"
        capabilities.update(self._capability_pins)
        return MappingProxyType(capabilities)

    async def prepare(self) -> None:
        """Artifact bytes were admitted at construction; D1 guard runs per read."""

    def open_request(self, scope: ExecutionScope):
        return self._request(scope)

    @asynccontextmanager
    async def _request(self, scope: ExecutionScope) -> AsyncGenerator[None]:
        if (
            not permits_scope(scope, self._artifact.source_digest)
            or scope.lease_id in self._active
        ):
            raise SelectedRequestError("denied", "denied")
        self._active[scope.lease_id] = scope
        self._active_calls[scope.lease_id] = 0
        try:
            yield
        finally:
            self._active.pop(scope.lease_id, None)
            self._active_calls.pop(scope.lease_id, None)
            self._plans.pop(scope.lease_id, None)

    def prepare_selected(
        self, scope: ExecutionScope, calls: tuple[object, ...]
    ) -> object:
        if not permits_scope(scope, self._artifact.source_digest):
            raise SelectedRequestError("denied", "denied")
        if type(calls) is not tuple or not calls:
            raise SelectedRequestError("invalid", "unsupported")
        plans = []
        for spec in calls:
            if (
                type(spec) is not SelectedCallSpec
                or spec.selection.kind != "connection"
                or spec.call.operation not in self._routes
                or spec.call.scope is not scope
            ):
                raise SelectedRequestError("invalid", "unsupported")
            plans.append(_D1Plan(self, scope, spec.call, spec.selection))
        return _D1BatchPlan(self, scope, tuple(plans))

    def open_prepared_request(self, scope: ExecutionScope, prepared: object):
        if (
            type(prepared) is not _D1BatchPlan
            or prepared.owner is not self
            or prepared.scope is not scope
        ):
            raise ValueError("D1 prepared request scope differs")
        return self._open_prepared(prepared)

    @asynccontextmanager
    async def _open_prepared(self, batch_plan: _D1BatchPlan) -> AsyncGenerator[None]:
        async with self._request(batch_plan.scope):
            statements = [
                self._page_statement(
                    self._routes[plan.call.operation],
                    batch_plan.scope.principal.subject,
                    plan.selection,
                )
                for plan in batch_plan.plans
            ]
            rowsets = await self._guarded_batch(statements)
            for plan, rowset in zip(batch_plan.plans, rowsets, strict=True):
                plan.result = self._page_result(
                    self._routes[plan.call.operation],
                    batch_plan.scope.principal.subject,
                    plan.selection,
                    rowset,
                )
            self._plans[batch_plan.scope.lease_id] = batch_plan
            try:
                yield
                if not all(plan.used for plan in batch_plan.plans):
                    raise RuntimeError("prepared D1 routes were not consumed")
            finally:
                self._plans.pop(batch_plan.scope.lease_id, None)

    async def invoke_selected(
        self, call: OperationCall, selection: Selection
    ) -> OperationOutcome:
        scope = call.scope
        if (
            scope is None
            or self._active.get(scope.lease_id) is not scope
            or call.actor != scope.principal
            or call.actor.delegation is not None
            or call.actor.kind != "person"
        ):
            return OperationOutcome("denied", "", {}, "denied")
        route = self._routes.get(call.operation)
        if route is None:
            return OperationOutcome("invalid", "", {}, "unsupported")
        try:
            plan = self._plans.get(scope.lease_id)
            if plan is not None:
                selected_plan = next(
                    (
                        item
                        for item in plan.plans
                        if not item.used
                        and item.call == call
                        and item.selection == selection
                    ),
                    None,
                )
                if selected_plan is None or selected_plan.result is None:
                    raise SelectedRequestError("invalid", "unsupported")
                selected_plan.used = True
                result = selected_plan.result
            else:
                count = self._active_calls.get(scope.lease_id, 0) + 1
                self._active_calls[scope.lease_id] = count
                if count > 1 or selection.kind != "get_many":
                    raise SelectedRequestError("invalid", "unsupported")
                result = await self._get_many(route, call.actor.subject, selection)
        except SelectedRequestError as error:
            return OperationOutcome(error.status, "", {}, error.code)
        except Exception:
            return OperationOutcome("unavailable", "", {}, "native_refused")
        return OperationOutcome("succeeded", "", result)

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        route_name = self._joined_routes.get(call.operation)
        scope = call.scope
        if route_name is None:
            return OperationOutcome("invalid", "", {}, "unsupported")
        if (
            scope is None
            or call.actor != scope.principal
            or not permits_scope(scope, self._artifact.source_digest)
            or scope.consistency not in {None, "statement", "request-snapshot-1"}
        ):
            return OperationOutcome("denied", "", {}, "denied")
        try:
            if (
                call.phase != "invoke"
                or call.key is not None
                or call.confirmation is not None
                or set(call.inputs) != {"join"}
            ):
                raise SelectedRequestError("invalid", "unsupported")
            limit, chosen = _joined_call(
                call.inputs["join"], self._artifact, route_name
            )
            join = self._artifact.joins[route_name]
            rows = batch_rows(
                (
                    await self._guarded_batch([
                        self._db.prepare(join.page).bind(
                            call.actor.subject, call.actor.subject, None, None, limit
                        )
                    ])
                )[0]
            )
            expected = set(self._artifact.tables[join.root].fields) | {
                "target_" + field for field in self._artifact.tables[join.target].fields
            }
            if any(set(row) != expected for row in rows):
                raise SelectedRequestError("unavailable", "native_refused")
            fields = []
            for record, qualified, field in chosen:
                carrier = self._artifact.tables[record].fields[field]
                fields.append({
                    "owner": {"module": self._artifact.module, "record": record},
                    "fieldId": qualified,
                    "carrier": carrier,
                })
            tagged_rows = []
            for ordinal, row in enumerate(rows, 1):
                values = [
                    _scalar(
                        row[field if record == join.root else "target_" + field],
                        self._artifact.tables[record].fields[field],
                    )
                    for record, _qualified, field in chosen
                ]
                tagged_rows.append([ordinal, *values])
            return OperationOutcome(
                "succeeded",
                "",
                {
                    "schema": self._artifact.source_digest,
                    "table": {
                        "version": "umf.d1-joined-read-result/1",
                        "artifactDigest": self._artifact.digest,
                        "sourceDigest": self._artifact.source_digest,
                        "targetBindingDigest": self._artifact.digest,
                        "root": {"module": self._artifact.module, "record": join.root},
                        "relationship": {
                            "module": self._artifact.module,
                            "id": route_name,
                        },
                        "selection": fields,
                        "rows": tagged_rows,
                    },
                },
            )
        except SelectedRequestError as error:
            return OperationOutcome(
                error.status, "", {}, error.code or "native_refused"
            )
        except Exception:
            return OperationOutcome("unavailable", "", {}, "native_refused")

    async def aclose(self) -> None:
        if self._active:
            raise RuntimeError("D1 scopes must close before provider")

    async def _get_many(
        self, route: D1Route, owner: str, selection: Selection
    ) -> Mapping[str, object]:
        record = route.record
        table = self._artifact.tables[record]
        keys = selection.keys
        if type(keys) is not tuple or len(keys) > _MAX_KEYS:
            raise SelectedRequestError("invalid", "unsupported")
        _validate_fields(selection.fields, table, self._artifact.module)
        if any(type(key) is not SelectedKey for key in keys):
            raise SelectedRequestError("invalid", "unsupported")
        statement_list = [
            self._db.prepare(table.get).bind(
                owner, _key_string(key, record, self._artifact.module, route.key_id)
            )
            for key in keys
        ]
        rows: list[Mapping[str, object] | None] = []
        rowsets = await self._guarded_batch(statement_list)
        for rowset in rowsets:
            rows.append(_first_row(rowset))
        nodes = [
            None if row is None else _node(row, record, table, key, selection.fields)
            for row, key in zip(rows, keys, strict=True)
        ]
        return {
            "version": "batten.selected-result/1",
            "kind": "get_many",
            "items": nodes,
        }

    async def _page(
        self, route: D1Route, owner: str, selection: Selection
    ) -> Mapping[str, object]:
        rowset = (
            await self._guarded_batch([self._page_statement(route, owner, selection)])
        )[0]
        return self._page_result(route, owner, selection, rowset)

    def _page_statement(
        self, route: D1Route, owner: str, selection: Selection
    ) -> D1Statement:
        record = route.record
        table = self._artifact.tables[record]
        first, after = selection.first, selection.after
        if type(first) is not int or not 0 <= first <= _MAX_PAGE:
            raise SelectedRequestError("invalid", "unsupported")
        _validate_fields(selection.fields, table, self._artifact.module)
        last = _read_cursor(after, self._cursor_secret, self._artifact, record, owner)
        return self._db.prepare(table.page).bind(owner, last, last, first + 1)

    def _page_result(
        self, route: D1Route, owner: str, selection: Selection, rowset: object
    ) -> Mapping[str, object]:
        record = route.record
        table = self._artifact.tables[record]
        first, after = selection.first, selection.after
        if first is None:
            raise SelectedRequestError("invalid", "unsupported")
        rows = batch_rows(rowset)
        has_next = len(rows) > first
        rows = rows[:first]
        edges = []
        for row in rows:
            raw_key = row.get(table.key)
            if type(raw_key) is not str:
                raise SelectedRequestError("unavailable", "native_refused")
            key = SelectedKey(
                (self._artifact.module, record),
                route.key_id,
                ({"string": raw_key},),
            )
            edges.append({
                "cursor": _write_cursor(
                    raw_key, self._cursor_secret, self._artifact, record, owner
                ),
                "node": _node(row, record, table, key, selection.fields),
            })
        return {
            "version": "batten.selected-result/1",
            "kind": "connection",
            "edges": edges,
            "hasNextPage": has_next,
            "hasPreviousPage": after is not None,
        }

    async def _guarded_batch(self, data: Sequence[D1Statement]) -> Sequence[object]:
        # Guard is the first statement in the same atomic batch as every data read.
        result = await self._db.batch([self._db.prepare(self._artifact.guard), *data])
        if len(result) != len(data) + 1:
            raise SelectedRequestError("unavailable", "guard_failed")
        guard = _first_row(result[0])
        if (
            guard is None
            or set(guard) != {"head"}
            or guard["head"] != self._artifact.head
        ):
            raise SelectedRequestError("unavailable", "guard_failed")
        return result[1:]


__all__ = [
    "D1Artifact",
    "D1BatchAdapter",
    "D1Database",
    "D1PrimaryBatch",
    "D1Route",
    "GeneratedD1Execution",
]
