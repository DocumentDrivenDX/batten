"""The closed subset of `databricks.yml` that Batten admits.

The entry file must be JSON, which every YAML parser reads, so this module needs no YAML
dependency. Resources are limited to jobs, pipelines, schemas and volumes. Anything that
could run code on the operator's machine, or create a resource Batten does not own (tables,
for one), is refused before the first native call."""

from __future__ import annotations

import json
from collections.abc import Mapping

from ._values import AssetError

KINDS = frozenset({"jobs", "pipelines", "schemas", "volumes"})
TOP = frozenset({"bundle", "variables", "resources", "targets", "workspace"})
FORBIDDEN = frozenset({
    "artifacts",
    "scripts",
    "sync",
    "include",
    "run_as",
    "permissions",
})
ENTRY = "databricks.yml"


def _unsupported(detail: str) -> AssetError:
    return AssetError("asset_unsupported", detail)


def _walk(node: object, depth: int = 0) -> None:
    if depth > 24:
        raise _unsupported("bundle nesting")
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in FORBIDDEN:
                raise _unsupported(f"bundle key {key}")
            if key == "lookup":
                raise _unsupported("bundle variable lookup")
            _walk(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            _walk(item, depth + 1)


def _kinds(resources: object) -> dict[str, list[str]]:
    if not isinstance(resources, Mapping):
        raise _unsupported("bundle resources")
    found: dict[str, list[str]] = {}
    for kind, items in resources.items():
        if kind not in KINDS or not isinstance(items, Mapping):
            raise _unsupported(f"resource kind {kind}")
        found[kind] = sorted(str(key) for key in items)
    return found


def parse_bundle(files: Mapping[str, bytes]) -> dict[str, list[str]]:
    """The resource keys per kind of the package's entry file, or `asset_unsupported`."""
    entries = [name for name in files if name == ENTRY or name.endswith("/" + ENTRY)]
    if len(entries) != 1:
        raise _unsupported("bundle entry")
    try:
        doc = json.loads(files[entries[0]])
    except ValueError:
        raise _unsupported("bundle entry is not JSON") from None
    if not isinstance(doc, Mapping) or not set(doc) <= TOP:
        raise _unsupported("bundle top-level key")
    _walk(doc)
    found = _kinds(doc.get("resources", {}))
    targets = doc.get("targets", {})
    if not isinstance(targets, Mapping):
        raise _unsupported("bundle targets")
    for target in targets.values():
        if isinstance(target, Mapping) and "resources" in target:
            for kind, keys in _kinds(target["resources"]).items():
                found.setdefault(kind, []).extend(keys)
    return found
