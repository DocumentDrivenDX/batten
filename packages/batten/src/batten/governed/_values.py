"""Declared sources, operations, results and the error type (CONTRACT-017)."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
TABLE = re.compile(r"[A-Za-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+")
COLUMN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
Scalar = str | int | float | bool | None


class GovernedError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if " " in detail else code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class SourceSpec:
    id: str
    table: str
    access: str
    columns: tuple[str, ...] = ()


@dataclass(frozen=True)
class Select:
    table: str
    columns: tuple[str, ...]
    where: Mapping[str, Scalar] = field(default_factory=dict)
    order_by: tuple[tuple[str, bool], ...] = ()
    limit: int = 100


@dataclass(frozen=True)
class Insert:
    table: str
    values: Mapping[str, Scalar]


@dataclass(frozen=True)
class Update:
    table: str
    values: Mapping[str, Scalar]
    where: Mapping[str, Scalar]


@dataclass(frozen=True)
class Delete:
    table: str
    where: Mapping[str, Scalar]


@dataclass(frozen=True)
class Result:
    platform: str
    served_at: datetime
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Scalar, ...], ...] = ()
    affected: int = 0
    truncated: bool = False


@dataclass(frozen=True)
class TableGrants:
    platform: str
    served_at: datetime
    tables: Mapping[str, str]


@dataclass(frozen=True)
class GrantsReport:
    platform: str
    served_at: datetime
    sources: Mapping[str, str]
    statements: Mapping[str, str]


def _items(value: object) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise GovernedError("invalid_request", "sources")
    return value


def _source(item: object) -> SourceSpec:
    if not isinstance(item, Mapping) or not {"id", "table", "access"} <= item.keys():
        raise GovernedError("invalid_request", "source")
    if not set(item) <= {"id", "table", "access", "columns"}:
        raise GovernedError("invalid_request", "source")
    ident, table, access = item["id"], item["table"], item["access"]
    raw = item.get("columns", ())
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise GovernedError("invalid_request", "columns")
    columns = tuple(str(c) if isinstance(c, str) else "" for c in raw)
    valid = (
        isinstance(ident, str)
        and NAME.fullmatch(ident) is not None
        and isinstance(table, str)
        and TABLE.fullmatch(table) is not None
        and access in ("read", "write")
        and all(COLUMN.fullmatch(c) for c in columns)
        and len(set(columns)) == len(columns)
    )
    if not valid:
        raise GovernedError("invalid_request", "source")
    return SourceSpec(str(ident), str(table), str(access), columns)


def parse_sources(settings: object) -> tuple[SourceSpec, ...]:
    found = tuple(_source(item) for item in _items(settings))
    if len({s.id for s in found}) != len(found):
        raise GovernedError("invalid_request", "sources")
    return found


def parse_settings(settings: object) -> tuple[SourceSpec, ...]:
    if not isinstance(settings, Mapping) or not {"sources"} <= set(settings) <= {
        "sources",
        "statements",
    }:
        raise GovernedError("invalid_request", "settings")
    return parse_sources(settings["sources"])
