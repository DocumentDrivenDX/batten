"""Read exact UMF source from the first Batten bundle format."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, cast
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from batten.contracts import ArtifactRef, Operation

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


def _operations(tables: dict[str, object]) -> tuple[Operation, ...]:
    operations: list[Operation] = []
    for item in _array(tables.get("commands")):
        command = _object(item)
        kind = _object(command.get("body")).get("kind")
        if command.get("version") != "umf.table-operation/0.1" or "batch" in command:
            raise ValueError("unsupported table command profile")
        semantics = (command.get("consistency"), command.get("replay"))
        if (kind, semantics) not in (
            ("read", ("statement", "none")),
            ("insert", ("transaction", "caller-key-required")),
        ):
            raise ValueError("unsupported table command kind or replay profile")
        operations.append(Operation(_name(command.get("id")), kind == "insert"))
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


def load_bundle(path: Path) -> Bundle:
    artifact, source, document = read_application(path)
    title = document.get("title", artifact.id)
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
        raise ValueError("invalid application title")
    module, operations = _model(document)
    return Bundle(artifact, source, title, module, operations)
