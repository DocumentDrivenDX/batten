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
    """A refusal with a stable code: `unknown_source`, `permission_denied`,
    `source_refused`, `unavailable`, `invalid_request`, `capability_unavailable`,
    `warehouse_refused`, `unknown_statement` or `uncertain` (a write that may have happened: look
    before repeating it). A detail that is a sentence is part of the message, so the caller can
    read what to do. It never carries a row or a credential."""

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
    """What the platform returned and when: staleness is visible (rule 3)."""

    platform: str
    served_at: datetime
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Scalar, ...], ...] = ()
    affected: int = 0
    truncated: bool = False  # a named statement had more rows than its limit


@dataclass(frozen=True)
class TableGrants:
    """What an executor's platform says one person may do: `none`, `read` or `write` for
    each table it could answer for. A table it leaves out is unknown."""

    platform: str
    served_at: datetime
    tables: Mapping[str, str]


@dataclass(frozen=True)
class GrantsReport:
    """`none`, `read`, `write` or `unknown` for each declared source and statement."""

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
    """Validate `settings.sources` against `governed-data.schema.json`."""
    found = tuple(_source(item) for item in _items(settings))
    if len({s.id for s in found}) != len(found):
        raise GovernedError("invalid_request", "sources")
    return found


def parse_settings(settings: object) -> tuple[SourceSpec, ...]:
    """Validate the requirement settings object and return its sources. `parse_statements`
    reads the optional `statements` of the same object."""
    if not isinstance(settings, Mapping) or not {"sources"} <= set(settings) <= {
        "sources",
        "statements",
    }:
        raise GovernedError("invalid_request", "settings")
    return parse_sources(settings["sources"])
