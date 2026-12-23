from __future__ import annotations

import re
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol, cast

from batten.contracts import EffectAuthority, recorded

_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,62}")
_CODES = {
    "DENIED": "denied",
    "INVALID": "invalid",
    "INVALID_CURSOR": "invalid",
    "PRECONDITION_FAILED": "precondition_failed",
    "CONFLICT": "precondition_failed",
}


class BatchTablesError(RuntimeError):
    def __init__(self, code: str, operation: str = ""):
        super().__init__(f"{code}: {operation}" if operation else code)
        self.code, self.operation = code, operation


@dataclass(frozen=True)
class BatchDeclaration:
    writes: frozenset[str]
    reads: frozenset[str]

    @property
    def operations(self) -> frozenset[str]:
        return self.writes | self.reads


@dataclass(frozen=True)
class BatchRows:
    rows: tuple[Mapping[str, object], ...]
    cursor: str | None


class BatchTablePort(Protocol):
    @property
    def operations(self) -> frozenset[str]: ...
    async def execute(
        self,
        operation: str,
        inputs: Mapping[str, object],
        *,
        key: str | None,
        mutation: bool,
        cursor: str | None = None,
    ) -> Mapping[str, object]: ...


def parse_batch_tables(declared: object) -> BatchDeclaration:
    if not isinstance(declared, Mapping) or not set(declared) <= {"writes", "reads"}:
        raise BatchTablesError("invalid_declaration")
    writes, reads = _names(declared.get("writes")), _names(declared.get("reads"))
    if not writes | reads or writes & reads:
        raise BatchTablesError("invalid_declaration")
    return BatchDeclaration(writes, reads)


def _names(value: object) -> frozenset[str]:
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not all(
        isinstance(name, str) and _NAME.fullmatch(name) for name in value
    ):
        raise BatchTablesError("invalid_declaration")
    return frozenset(cast(list[str], value))


class BatchTables:
    def __init__(
        self,
        declared: BatchDeclaration,
        port: BatchTablePort,
        authority: EffectAuthority | None,
    ):
        self._declared, self._port, self._authority = declared, port, authority

    async def write(
        self, operation: str, inputs: Mapping[str, object], *, key: str
    ) -> int:
        if operation not in self._declared.writes:
            raise await self._undeclared(operation, True)

        async def run() -> int:
            if not key:
                raise BatchTablesError("invalid", operation)
            return _affected(operation, await self._call(operation, inputs, key, None))

        return await recorded(
            self._authority, f"tables:batch:{operation}", True, run, BatchTablesError
        )

    async def read(
        self, operation: str, inputs: Mapping[str, object], *, cursor: str | None = None
    ) -> BatchRows:
        if operation not in self._declared.reads:
            raise await self._undeclared(operation, False)

        async def run() -> BatchRows:
            return _rows(operation, await self._call(operation, inputs, None, cursor))

        return await recorded(
            self._authority, f"tables:batch:{operation}", False, run, BatchTablesError
        )

    async def _undeclared(self, operation: str, mutation: bool) -> BatchTablesError:
        name = operation if _NAME.fullmatch(operation) else "-"
        error = BatchTablesError("undeclared_operation", name)
        if self._authority is not None:
            with suppress(Exception):
                await self._authority.observe(
                    f"tables:batch:{name}", error.code, mutation
                )
        return error

    async def _call(
        self,
        operation: str,
        inputs: Mapping[str, object],
        key: str | None,
        cursor: str | None,
    ) -> Mapping[str, object]:
        mutation = key is not None
        answer = await self._port.execute(
            operation, inputs, key=key, mutation=mutation, cursor=cursor
        )
        error, table = answer.get("error"), answer.get("table")
        if error is None and isinstance(table, Mapping):
            return cast(Mapping[str, object], table)
        code = error.get("code") if isinstance(error, Mapping) else None
        unknown = "uncertain" if mutation else "unavailable"
        raise BatchTablesError(_CODES.get(str(code), unknown), operation)


def _affected(operation: str, table: Mapping[str, object]) -> int:
    receipt = table.get("receipt")
    effects = receipt.get("effects") if isinstance(receipt, Mapping) else None
    if (
        table.get("status") not in {"applied", "recovered"}
        or table.get("durability") != "committed"
        or not isinstance(effects, list)
    ):
        raise BatchTablesError("uncertain", operation)
    try:
        return sum(int(effect["integerToken"]) for effect in effects)
    except (KeyError, TypeError, ValueError):
        raise BatchTablesError("uncertain", operation) from None


def _rows(operation: str, table: Mapping[str, object]) -> BatchRows:
    rows, cursor = table.get("rows"), table.get("cursor")
    if not isinstance(rows, list):
        raise BatchTablesError("unavailable", operation)
    return BatchRows(tuple(rows), cursor if isinstance(cursor, str) else None)


__all__ = [
    "BatchDeclaration",
    "BatchRows",
    "BatchTablePort",
    "BatchTables",
    "BatchTablesError",
    "parse_batch_tables",
]
