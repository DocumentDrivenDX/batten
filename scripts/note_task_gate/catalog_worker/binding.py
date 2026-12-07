"""Cloudflare's Python/JS D1 bridge at the Worker composition boundary."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol, cast


class _Prepared(Protocol):
    def bind(self, *values: object) -> _Prepared: ...


class _Primary(Protocol):
    def prepare(self, sql: str) -> _Prepared: ...
    async def batch(self, statements: list[_Prepared]) -> object: ...


class _SessionFactory(Protocol):
    def __call__(self, constraint: str) -> _Primary: ...


class D1PrimaryBatch:
    """Execute one batch against a fresh primary D1 session."""

    def __init__(self, binding: object) -> None:
        self._binding = binding

    async def __call__(
        self, statements: Sequence[tuple[str, tuple[object, ...]]]
    ) -> list[list[Mapping[str, object]]]:
        create_session = cast(_SessionFactory, getattr(self._binding, "withSession"))
        session = create_session("first-primary")
        prepared = []
        for sql, values in statements:
            statement = session.prepare(sql)
            prepared.append(statement.bind(*values) if values else statement)
        result = await session.batch(prepared)
        convert = getattr(result, "to_py", None)
        if callable(convert):
            result = convert()
        if not isinstance(result, list) or len(result) != len(statements):
            raise ValueError("D1 returned an unexpected batch")
        rows: list[list[Mapping[str, object]]] = []
        for entry in result:
            if (
                not isinstance(entry, Mapping)
                or entry.get("success") is not True
                or not isinstance(entry.get("results"), list)
                or any(not isinstance(row, Mapping) for row in entry["results"])
            ):
                raise ValueError("D1 returned an unsuccessful statement")
            rows.append([dict(row) for row in entry["results"]])
        return rows

    async def admin(
        self, statements: tuple[str, ...]
    ) -> list[list[Mapping[str, object]]]:
        return await self(tuple((sql, ()) for sql in statements))
