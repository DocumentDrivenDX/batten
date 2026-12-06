"""An application's declared storage needs: `settings.storage`, one object per resource."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ._values import StorageError

INTERFACE = "batten.storage.objects/1"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
OPERATIONS = frozenset({"read", "stat", "write", "delete", "list"})
FEATURES = frozenset({
    "create_only",
    "conditional_replace",
    "conditional_delete",
    "conditional_read",
    "read_range",
    "multipart_upload",
    "resumable_upload",
    "verified_transfer",
    "atomic_publish",
})
DOMAINS = frozenset({"native", "adapter_managed"})
_KEYS = frozenset({
    "resource",
    "interface",
    "operations",
    "features",
    "concurrency_domain",
})


@dataclass(frozen=True)
class Requirement:
    """What one application asks of one named resource; the host intersects it."""

    resource: str
    operations: frozenset[str]
    features: frozenset[str]
    concurrency_domain: str


def _members(raw: object, allowed: frozenset[str], minimum: int) -> frozenset[str]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise StorageError("invalid_request")
    found = frozenset(raw)
    if len(found) != len(raw) or len(found) < minimum or not found <= allowed:
        raise StorageError("invalid_request")
    return found


def _requirement(item: object) -> Requirement:
    if not isinstance(item, Mapping) or set(item) != _KEYS:
        raise StorageError("invalid_request")
    resource, domain = item["resource"], item["concurrency_domain"]
    if item["interface"] != INTERFACE or domain not in DOMAINS:
        raise StorageError("invalid_request")
    if not isinstance(resource, str) or not ID.fullmatch(resource):
        raise StorageError("invalid_request")
    return Requirement(
        resource,
        _members(item["operations"], OPERATIONS, 1),
        _members(item["features"], FEATURES, 0),
        str(domain),
    )


def parse_requirements(settings: object) -> tuple[Requirement, ...]:
    """Validate `settings.storage`: one requirement object per resource, no repeats."""
    if not isinstance(settings, Sequence) or isinstance(settings, (str, bytes)):
        raise StorageError("invalid_request")
    found = tuple(_requirement(item) for item in settings)
    if len({r.resource for r in found}) != len(found):
        raise StorageError("invalid_request")
    return found
