from __future__ import annotations

import base64
import json

from batten.storage import (
    Absent,
    Any,
    Condition,
    Digest,
    Limits,
    Matches,
    ProviderProfile,
    ReadCondition,
    StorageError,
)

from ._api import FilesBounds

DOCUMENTED = {
    "3.0": frozenset({
        "read_range",
        "conditional_read",
        "verified_transfer",
        "multipart_upload",
    }),
    "2.0": frozenset({"read_range"}),
}
PROVEN_ON_WORKSPACE: frozenset[str] = frozenset()
CONDITIONAL_WRITES = frozenset({
    "create_only",
    "conditional_replace",
    "conditional_delete",
})


def profile(
    bounds: FilesBounds, limits: Limits, assumed: frozenset[str]
) -> ProviderProfile:
    documented = DOCUMENTED.get(bounds.api)
    if documented is None:
        raise StorageError("invalid_request")
    base = documented | (PROVEN_ON_WORKSPACE if bounds.api == "3.0" else frozenset())
    features = base | (assumed if bounds.api == "3.0" else frozenset())
    return ProviderProfile(features, "native", "completion_only", limits)


def refuse_unsound_limits(bounds: FilesBounds, limits: Limits) -> None:
    if (
        limits.max_parts > bounds.max_parts
        or limits.max_part_bytes > bounds.max_part_bytes
        or limits.max_object_bytes > bounds.max_object_bytes
        or limits.max_part_bytes < bounds.min_part_bytes
    ):
        raise StorageError("invalid_request")


def required(
    operation: str,
    condition: Condition | ReadCondition = Any(),
    digest: Digest | None = None,
    ranged: bool = False,
) -> frozenset[str]:
    result: set[str] = set()
    if isinstance(condition, Absent):
        result.add("create_only")
    if isinstance(condition, Matches):
        result.add(
            {
                "read": "conditional_read",
                "write": "conditional_replace",
                "delete": "conditional_delete",
            }[operation]
        )
    if digest is not None:
        result.add("verified_transfer")
    if ranged:
        result.add("read_range")
    return frozenset(result)


def mint(key: str, etag: str) -> str:
    raw = json.dumps([key, etag], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def etag_of(key: str, version: str) -> str | None:
    try:
        padded = version + "=" * (-len(version) % 4)
        found_key, tag = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError):
        return None
    return tag if found_key == key and isinstance(tag, str) and tag else None
