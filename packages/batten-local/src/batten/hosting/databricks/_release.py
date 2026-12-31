from __future__ import annotations

from dataclasses import dataclass

from batten.contracts import ArtifactRef, Operation
from batten.entitlements import EntitlementSettings
from batten.hosting.local.artifacts import (
    TABLES,
    table_release,
)

from ._documents import pin

MAX_ARCHIVE = 4 * 1024 * 1024


@dataclass(frozen=True)
class Release:
    artifact: ArtifactRef
    title: str
    source: bytes
    names: tuple[str, ...]
    operations: tuple[Operation, ...]
    grants: dict[str, frozenset[str] | None]
    roles: frozenset[str]
    own_operations: bool = False
    jobs: frozenset[str] | None = None
    entitlements: EntitlementSettings | None = None


Pins = list[dict[str, str]]


def _check(approved: tuple[object, object], pins: Pins) -> None:
    if approved != (pins[0], pins):
        raise ValueError("release or hosted artifact pins differ")


def read_release(
    archived: bytes, renderer: dict[str, bytes], approved: tuple[object, object]
) -> Release:
    found = table_release(archived)
    _check(
        approved,
        [
            pin(found.artifact.id, found.source),
            pin("bundle", archived),
            *(pin(name, raw) for name, raw in renderer.items()),
        ],
    )
    roles = frozenset(role for held in found.grants.values() for role in held or ())
    return Release(
        found.artifact,
        found.title,
        found.source,
        tuple(operation.id for operation in found.operations),
        found.operations,
        {**found.grants, **{TABLES + n: held for n, held in found.tables.items()}},
        roles,
        own_operations=found.own,
        jobs=found.jobs,
        entitlements=found.entitlements,
    )
