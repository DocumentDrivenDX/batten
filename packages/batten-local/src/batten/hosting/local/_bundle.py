"""Read exact UMF source from the first Batten bundle format."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, cast
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from batten.contracts import ArtifactRef, Operation, attribute_slots
from batten.entitlements import (
    EntitlementSettings,
    check_operations,
    parse_entitlements,
)

from ._grants import Grants, named_roles, role_grant
from ._release_entitlements import parse_resource

_MAX_BYTES = 4 * 1024 * 1024
_MANIFEST = "manifest.json"
_APPLICATION = "application.umf.json"


@dataclass(frozen=True)
class Bundle:
    artifact: ArtifactRef
    source: bytes
    title: str
    module: str
    operations: tuple[Operation, ...]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate JSON member")
        values[key] = value
    return values


def _nonfinite(value: str) -> object:
    raise ValueError(f"nonfinite JSON number: {value}")


def parse_json(raw: str) -> object:
    return json.loads(raw, object_pairs_hook=_unique, parse_constant=_nonfinite)


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return cast(dict[str, object], value)


def _array(value: object) -> list[object]:
    if not isinstance(value, list):
        raise ValueError("expected JSON array")
    return cast(list[object], value)


def _name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}", value
    ):
        raise ValueError("invalid bundle identifier")
    return value


TABLES = "tables."  # how the table port names a command when it asks for a grant
READ = ("statement", "none")
WRITE = ("transaction", "caller-key-required")


def _operations(
    tables: dict[str, object], writes: frozenset[str] = frozenset({"insert"})
) -> tuple[Operation, ...]:
    operations: list[Operation] = []
    for item in _array(tables.get("commands")):
        command = _object(item)
        kind = _object(command.get("body")).get("kind")
        if command.get("version") != "umf.table-operation/0.1" or "batch" in command:
            raise ValueError("unsupported table command profile")
        semantics = (command.get("consistency"), command.get("replay"))
        if not (
            (kind == "read" and semantics == READ)
            or (kind in writes and semantics == WRITE)
        ):
            raise ValueError("unsupported table command kind or replay profile")
        operations.append(Operation(_name(command.get("id")), kind != "read"))
    if not operations or len({entry.id for entry in operations}) != len(operations):
        raise ValueError("declared table commands must be nonempty and unique")
    return tuple(operations)


def _model(document: dict[str, object]) -> tuple[str, tuple[Operation, ...]]:
    if (
        document.get("umf") != "0.10.0"
        or document.get("vocabularies") != {"umf.tables": {"version": "0.1.0"}}
        or document.get("extensions", {}) != {}
    ):
        raise ValueError("unsupported UMF vocabulary or version")
    modules = _array(document.get("modules"))
    if len(modules) != 1:
        raise ValueError("exactly one UMF module required")
    module = _object(modules[0])
    extensions = _object(module.get("extensions"))
    if set(extensions) != {"umf.tables"} or module.get("relationships", []) != []:
        raise ValueError("unsupported module extension or relationship")
    for entry in _array(module.get("elements")):
        if _object(entry).get("extensions", {}) != {}:
            raise ValueError("unsupported element extension")
    tables = _object(extensions["umf.tables"])
    if (
        tables.get("profile") != "postgresql18/0.1"
        or len(_array(tables.get("tables"))) != 1
    ):
        raise ValueError("exactly one PostgreSQL 18 table required")
    return _name(module.get("id")), _operations(tables)


# Members a prepared inventory may add (SD-007 §2): hook modules and capability settings.
HOOK = re.compile(r"hooks/([A-Za-z0-9][A-Za-z0-9_.-]*)\.mjs")
SETTINGS = "capabilities.json"


def _extra(name: str) -> bool:
    return name == SETTINGS or HOOK.fullmatch(name) is not None


def archive_files(path: Path) -> dict[str, bytes]:
    with path.open("rb") as stream:
        if stream.seek(0, 2) > _MAX_BYTES:
            raise ValueError("bundle archive exceeds size limit")
        return _archive_contents(stream)


def _archive_contents(stream: BinaryIO) -> dict[str, bytes]:
    try:
        with ZipFile(stream) as archive:
            entries = archive.infolist()
            names = {entry.orig_filename for entry in entries}
            base = {_MANIFEST, _APPLICATION}
            worker = base | {"prepared.json", "worker.mjs"}
            # A prepared inventory may also carry hook modules and capability settings.
            core = {name for name in names if not (worker <= names and _extra(name))}
            if len(entries) != len(names) or core not in (
                base,
                worker,
                worker | {"app.js", "app.css"},
            ):
                raise ValueError(
                    "expected exactly manifest.json and application.umf.json or a supported prepared inventory"
                )
            if sum(entry.file_size for entry in entries) > _MAX_BYTES:
                raise ValueError("bundle contents exceed size limit")
            if any(
                entry.flag_bits & 1
                or entry.compress_type not in {ZIP_STORED, ZIP_DEFLATED}
                for entry in entries
            ):
                raise ValueError("unsupported bundle archive encoding")
            return {name: archive.read(name) for name in names}
    except (BadZipFile, EOFError) as error:
        raise ValueError("invalid ZIP bundle") from error


def read_application(path: Path) -> tuple[ArtifactRef, bytes, dict[str, object]]:
    files = archive_files(path)
    raw, source = files[_MANIFEST], files[_APPLICATION]
    bundle = _object(parse_json(raw.decode("utf-8")))
    if (
        set(bundle) != {"format", "application"}
        or bundle["format"] != "batten.bundle/1"
    ):
        raise ValueError("unsupported app bundle envelope")
    return check_application(bundle["application"], source)


def check_application(
    descriptor: object, source: bytes
) -> tuple[ArtifactRef, bytes, dict[str, object]]:
    app = _object(descriptor)
    if set(app) != {"id", "sha256", "path"} or app["path"] != _APPLICATION:
        raise ValueError("invalid application artifact")
    name = _name(app["id"])
    digest = hashlib.sha256(source).hexdigest()
    if app["sha256"] != digest:
        raise ValueError("application digest differs")
    document = _object(parse_json(source.decode("utf-8")))
    if document.get("id") != name:
        raise ValueError("application document ID differs")
    return ArtifactRef(name, digest), source, document


def _title(artifact: ArtifactRef, document: dict[str, object]) -> str:
    title = document.get("title", artifact.id)
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
        raise ValueError("invalid application title")
    return title


def load_bundle(path: Path) -> Bundle:
    artifact, source, document = read_application(path)
    module, operations = _model(document)
    return Bundle(artifact, source, _title(artifact, document), module, operations)


@dataclass(frozen=True)
class TableRelease:
    """A table-only bundle for a host that serves installed UMF tables. `grants` says who may
    call each operation: the manifest's `authorization` of the table commands or, when `own`,
    the roles of the application's own `operations`. `tables` is what the table port allows,
    by table command. `jobs` are the own operations the batch actor may run as job functions."""

    artifact: ArtifactRef
    source: bytes
    title: str
    operations: tuple[Operation, ...]
    grants: Grants
    tables: Grants
    own: bool = False
    jobs: frozenset[str] = frozenset()
    entitlements: EntitlementSettings | None = None


def _own_operations(
    declared: object,
) -> tuple[tuple[Operation, ...], Grants, frozenset[str]]:
    """The manifest's `operations` (SD-012): what the application's own code answers, who may
    call it, and which of them the batch actor may run as a job function."""
    operations: list[Operation] = []
    grants: Grants = {}
    jobs: set[str] = set()
    for item in _array(declared):
        entry = _object(item)
        required = {"id", "mutation", "roles"}
        optional = {"timeout_seconds", "attributes", "resource", "job"}
        if not required <= set(entry) <= required | optional:
            raise ValueError("an operation needs id, mutation and roles")
        name, mutation = _name(entry["id"]), entry["mutation"]
        if name.startswith(TABLES):
            raise ValueError(f"operation {name} has a name of the table port")
        timeout = entry.get("timeout_seconds", 1)
        if (
            not isinstance(mutation, bool)
            or not isinstance(entry.get("job", False), bool)
            or isinstance(timeout, bool)
            or not isinstance(timeout, int | float)
            or not 0 < timeout < math.inf
        ):
            raise ValueError(f"operation {name} is not declared correctly")
        operations.append(
            Operation(
                name,
                mutation,
                attributes=attribute_slots(entry.get("attributes", {})),
                timeout_seconds=timeout if "timeout_seconds" in entry else None,
                resource=parse_resource(entry["resource"])
                if "resource" in entry
                else None,
            )
        )
        if roles := named_roles(entry["roles"]):  # absent: nobody may call it
            grants[name] = roles
        if entry.get("job", False):
            jobs.add(name)
    if len({operation.id for operation in operations}) != len(operations):
        raise ValueError("an operation is declared twice")
    return tuple(operations), grants, frozenset(jobs)


def _entitlements(
    declared: object, operations: tuple[Operation, ...]
) -> EntitlementSettings | None:
    """The manifest's `entitlements`, which must cover every `resource` (CONTRACT-035)."""
    if declared is None:
        if named := [o.id for o in operations if o.resource is not None]:
            raise ValueError(
                f"operations name a resource without entitlements: {', '.join(named)}"
            )
        return None
    settings = parse_entitlements(declared)
    check_operations(settings, {operation.id: operation for operation in operations})
    return settings


def with_operations(
    raw: bytes,
    operations: Sequence[Operation],
    roles: Mapping[str, Collection[str]],
    *,
    entitlements: Mapping[str, object] | None = None,
    jobs: Collection[str] = (),
) -> bytes:
    """The table-only bundle `raw` with the manifest's `operations` written from the ones the
    application gives its local host, and from who may call each. An operation that `roles`
    leaves out is for nobody. `entitlements` are the settings of CONTRACT-035, as the local
    host takes them. `jobs` names the operations the batch actor may run as job functions; it
    needs one of their roles too. `selection_kinds` is left out: these hosts take no selections."""
    unknown = sorted(set(roles) - {operation.id for operation in operations})
    if unknown:
        raise ValueError(
            f"roles name operations that are not declared: {', '.join(unknown)}"
        )
    strange = sorted(set(jobs) - {operation.id for operation in operations})
    if strange:
        raise ValueError(
            f"job operations are not declared operations: {', '.join(strange)}"
        )
    if any(isinstance(held, str) for held in roles.values()):
        raise ValueError("each operation needs a list of roles")
    files = _archive_contents(BytesIO(raw))
    manifest = _object(parse_json(files[_MANIFEST].decode("utf-8")))
    manifest["operations"] = [
        {
            "id": operation.id,
            "mutation": operation.mutation,
            "roles": sorted(roles.get(operation.id, ())),
            **(
                {}
                if operation.timeout_seconds is None
                else {"timeout_seconds": operation.timeout_seconds}
            ),
            **(
                {"attributes": dict(operation.attributes)}
                if operation.attributes
                else {}
            ),
            **({"job": True} if operation.id in jobs else {}),
            **(
                {}
                if operation.resource is None
                else {"resource": asdict(operation.resource)}
            ),
        }
        for operation in operations
    ]
    manifest.pop("entitlements", None)
    if entitlements is not None:
        manifest["entitlements"] = dict(entitlements)
    files[_MANIFEST] = (json.dumps(manifest, indent=2) + "\n").encode()
    written = BytesIO()
    with ZipFile(written, "w") as archive:
        for name in sorted(files):  # one date, so the same release has the same digest
            entry = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            archive.writestr(entry, files[name], ZIP_DEFLATED)
    table_release(written.getvalue())
    return written.getvalue()


def table_release(raw: bytes) -> TableRelease:
    """Read the bundle. UMF checked the model when the operator prepared its migration, and
    the host refuses a model that is not the installed one, so only the operations are read."""
    if len(raw) > _MAX_BYTES:
        raise ValueError("bundle archive exceeds size limit")
    files = _archive_contents(BytesIO(raw))
    manifest = _object(parse_json(files[_MANIFEST].decode("utf-8")))
    own = "operations" in manifest
    if own and "authorization" in manifest:
        raise ValueError("a bundle has operations or authorization, never both")
    declared = manifest.pop("operations" if own else "authorization", {})
    entitled = manifest.pop("entitlements", None) if own else None
    if (
        set(manifest) != {"format", "application"}
        or manifest["format"] != "batten.bundle/1"
        or set(files) != {_MANIFEST, _APPLICATION}
    ):
        raise ValueError("a table deployment needs a bundle with tables and no worker")
    artifact, source, document = check_application(
        manifest["application"], files[_APPLICATION]
    )
    modules = _array(document.get("modules"))
    if document.get("umf") != "0.10.0" or len(modules) != 1:
        raise ValueError("exactly one UMF module required")
    extensions = _object(_object(modules[0]).get("extensions"))
    tables = _object(extensions.get("umf.tables"))
    title = _title(artifact, document)
    if own:
        operations, grants, jobs = _own_operations(declared)
        # The application's code calls the commands as the person, under UMF's row rules.
        commands: Grants = {
            _name(_object(command).get("id")): None
            for command in _array(tables.get("commands"))
        }
        return TableRelease(
            artifact,
            source,
            title,
            operations,
            grants,
            commands,
            own=True,
            jobs=jobs,
            entitlements=_entitlements(entitled, operations),
        )
    operations = _operations(tables, frozenset({"insert", "update", "delete"}))
    authorization = _object(declared)
    if not set(authorization) <= {operation.id for operation in operations}:
        raise ValueError(
            "authorization names an operation the release does not declare"
        )
    allowed: Grants = {n: role_grant(value) for n, value in authorization.items()}
    return TableRelease(artifact, source, title, operations, allowed, allowed)
