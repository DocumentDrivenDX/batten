"""Strict versioned artifact and nominal D1 request-plan values."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import cast

from batten.contracts import ExecutionScope, OperationCall, Selection

_VERSION = "umf.d1-read/1"
_MAX_ARTIFACT_BYTES = 1_048_576
_D1_ADMIT_TOKEN = object()


@dataclass(frozen=True, slots=True)
class D1Table:
    key: str
    fields: Mapping[str, str]
    get: str
    page: str


@dataclass(frozen=True, slots=True)
class D1Join:
    root: str
    target: str
    page: str


@dataclass(frozen=True, slots=True)
class D1Route:
    record: str
    key_id: str


@dataclass(slots=True)
class _D1Plan:
    owner: object
    scope: ExecutionScope
    call: OperationCall
    selection: Selection
    result: Mapping[str, object] | None = None
    used: bool = False


@dataclass(slots=True)
class _D1BatchPlan:
    owner: object
    scope: ExecutionScope
    plans: tuple[_D1Plan, ...]


@dataclass(frozen=True, slots=True)
class D1Artifact:
    """Strictly admitted immutable JSON artifact; SHA pins its exact bytes."""

    digest: str
    source_digest: str
    module: str
    policy: str
    head: str
    guard: str
    schema: tuple[str, ...]
    tables: Mapping[str, D1Table]
    joins: Mapping[str, D1Join]
    _issuer: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer is not _D1_ADMIT_TOKEN:
            raise ValueError("D1 artifacts must be admitted from pinned bytes")

    @classmethod
    def admit(cls, body: bytes, expected_sha256: str) -> D1Artifact:
        if (
            type(body) is not bytes
            or len(body) > _MAX_ARTIFACT_BYTES
            or not _digest(expected_sha256)
            or hashlib.sha256(body).hexdigest() != expected_sha256
        ):
            raise ValueError("D1 artifact digest differs")
        try:
            raw = json.loads(body)
        except (ValueError, UnicodeError):
            raise ValueError("D1 artifact JSON is invalid") from None
        if not isinstance(raw, dict) or raw.get("version") != _VERSION:
            raise ValueError("D1 artifact version differs")
        required = {
            "version",
            "sourceSha256",
            "module",
            "policy",
            "head",
            "guard",
            "schema",
            "tables",
            "joins",
        }
        if set(raw) != required:
            raise ValueError("D1 artifact shape differs")
        source_digest = _need_digest(raw["sourceSha256"])
        head = _need_digest(raw["head"])
        module, policy, guard = raw["module"], raw["policy"], raw["guard"]
        if (
            type(module) is not str
            or not module
            or policy != "worker-owner/1"
            or type(guard) is not str
            or not guard.startswith("SELECT ")
        ):
            raise ValueError("D1 artifact policy differs")
        schema = _strings(raw["schema"])
        tables = _tables(raw["tables"])
        joins = _joins(raw["joins"], tables)
        return cls(
            expected_sha256,
            source_digest,
            module,
            policy,
            head,
            guard,
            schema,
            MappingProxyType(tables),
            MappingProxyType(joins),
            _D1_ADMIT_TOKEN,
        )

    @classmethod
    def load(cls, path: str | Path, expected_sha256: str) -> D1Artifact:
        return cls.admit(Path(path).read_bytes(), expected_sha256)


def _digest(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _need_digest(value: object) -> str:
    if not _digest(value):
        raise ValueError("D1 artifact digest pin is invalid")
    return cast(str, value)


def _strings(value: object) -> tuple[str, ...]:
    if (
        type(value) is not list
        or not value
        or any(type(item) is not str or not item for item in value)
    ):
        raise ValueError("D1 artifact SQL list is invalid")
    return tuple(cast(list[str], value))


def _tables(value: object) -> dict[str, D1Table]:
    if not isinstance(value, dict) or not value:
        raise ValueError("D1 artifact tables are unavailable")
    output: dict[str, D1Table] = {}
    for name, raw in value.items():
        if (
            type(name) is not str
            or not name
            or not isinstance(raw, dict)
            or set(raw) != {"key", "fields", "get", "page"}
        ):
            raise ValueError("D1 artifact table shape differs")
        fields = raw["fields"]
        if (
            not isinstance(fields, dict)
            or not fields
            or any(
                type(field) is not str
                or not field
                or carrier not in {"string", "boolean", "decimal2"}
                for field, carrier in fields.items()
            )
        ):
            raise ValueError("D1 artifact Field profile differs")
        if raw["key"] not in fields or any(
            type(raw[key]) is not str or not raw[key].startswith("SELECT ")
            for key in ("get", "page")
        ):
            raise ValueError("D1 artifact table SQL differs")
        output[name] = D1Table(
            cast(str, raw["key"]),
            MappingProxyType(dict(fields)),
            cast(str, raw["get"]),
            cast(str, raw["page"]),
        )
    return output


def _joins(value: object, tables: Mapping[str, D1Table]) -> dict[str, D1Join]:
    if not isinstance(value, dict):
        raise ValueError("D1 artifact joins are invalid")
    output: dict[str, D1Join] = {}
    for name, raw in value.items():
        if (
            type(name) is not str
            or not name
            or not isinstance(raw, dict)
            or set(raw) != {"root", "target", "page"}
            or raw["root"] not in tables
            or raw["target"] not in tables
            or type(raw["page"]) is not str
            or not raw["page"].startswith("SELECT ")
        ):
            raise ValueError("D1 artifact join shape differs")
        output[name] = D1Join(
            cast(str, raw["root"]), cast(str, raw["target"]), cast(str, raw["page"])
        )
    return output
