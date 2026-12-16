"""Read the release of a deployment: a prepared worker's bundle, or a table-only one."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from batten.contracts import ArtifactRef, Operation
from batten.entitlements import EntitlementSettings
from batten.hosting.local.artifacts import (
    TABLES,
    parse_json,
    prepare_release,
    release_operations,
    table_release,
)
from batten.umf_postgres.local.install_plan import INSTALL_PLAN, read_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand

from ._channels import profile_of
from ._documents import bounded, pin

MAX_ARCHIVE = 4 * 1024 * 1024


@dataclass(frozen=True)
class Release:
    """`command`, `worker` and `ddl` belong to a prepared worker; tables have none. `roles`
    are the ones the application declares. `own_operations`: its own code answers them, and
    only those in `jobs` may be job functions. A prepared worker's may all be: `jobs` is None."""

    artifact: ArtifactRef
    title: str
    source: bytes
    names: tuple[str, ...]
    operations: tuple[Operation, ...]
    grants: dict[str, frozenset[str] | None]
    roles: frozenset[str]
    command: PreparedCommand | None = None
    worker: bytes = b""
    ddl: tuple[str, ...] = ()
    own_operations: bool = False
    jobs: frozenset[str] | None = None
    entitlements: EntitlementSettings | None = None
    companions: Mapping[str, frozenset[str]] = field(default_factory=dict)


Pins = list[dict[str, str]]


def _check(approved: tuple[object, object], pins: Pins) -> None:
    """The release the environment names, then every artifact of the application."""
    if approved != (pins[0], pins):
        raise ValueError("release or hosted artifact pins differ")


def read_release(
    archived: bytes,
    directory: Path,
    renderer: dict[str, bytes],
    approved: tuple[object, object],
    *,
    tables: bool,
) -> Release:
    """Verify and parse the same bytes. Never extract or execute local archive members."""
    pages = [pin(name, raw) for name, raw in renderer.items()]
    if tables:
        return _tables(archived, pages, approved)
    artifact, command, title, source, grants, slots, entitled, companions = (
        prepare_release(archived)
    )
    worker = bounded(directory / "worker.mjs", MAX_ARCHIVE)
    installation = bounded(directory / INSTALL_PLAN, MAX_ARCHIVE)
    _check(
        approved,
        [
            pin(artifact.id, source),
            pin("bundle", archived),
            pin(profile_of(command), worker),
            *pages,
            pin(INSTALL_PLAN, installation),
        ],
    )
    doc = cast(dict[str, Any], parse_json(source.decode()))
    names = tuple(command.value["operations"])
    return Release(
        artifact,
        title,
        source,
        names,
        entitled.apply(release_operations(names, slots)),
        grants,
        frozenset(role["id"] for role in doc["extensions"]["umf.app"]["roles"]),
        command,
        worker,
        read_install_plan(command, installation),
        entitlements=entitled.settings,
        companions=companions,
    )


def _tables(archived: bytes, pages: Pins, approved: tuple[object, object]) -> Release:
    found = table_release(archived)
    _check(
        approved,
        [pin(found.artifact.id, found.source), pin("bundle", archived), *pages],
    )
    roles = frozenset(role for held in found.grants.values() for role in held or ())
    return Release(
        found.artifact,
        found.title,
        found.source,
        tuple(operation.id for operation in found.operations),
        found.operations,
        # The table port asks again, for the table command under a name of its own.
        {**found.grants, **{TABLES + n: held for n, held in found.tables.items()}},
        roles,
        own_operations=found.own,
        jobs=found.jobs,
        entitlements=found.entitlements,
    )
