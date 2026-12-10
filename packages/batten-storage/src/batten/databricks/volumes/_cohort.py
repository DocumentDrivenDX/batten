"""What each Files API version lets the adapter claim, and what only a workspace run decides."""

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

# Documented conditional reads, ranges, adapter-side digests and multipart upload.
DOCUMENTED = {
    "3.0": frozenset({
        "read_range",
        "conditional_read",
        "verified_transfer",
        "multipart_upload",
    }),
    "2.0": frozenset({"read_range"}),
}
# Claimed only once probes P1 and P2 (`batten.databricks.volumes.probes`) show the service
# evaluates `If-None-Match`/`If-Match` at the commit point. Until a workspace run proves it and
# this constant changes, a requirement for any of them is refused at admission.
PROVEN_ON_WORKSPACE: frozenset[str] = frozenset()
CONDITIONAL_WRITES = frozenset({
    "create_only",
    "conditional_replace",
    "conditional_delete",
})


def profile(
    bounds: FilesBounds, limits: Limits, assumed: frozenset[str]
) -> ProviderProfile:
    """`assumed` is for tests and probes only: features claimed without a workspace proof."""
    documented = DOCUMENTED.get(bounds.api)
    if documented is None:
        raise StorageError("invalid_request")
    base = documented | (PROVEN_ON_WORKSPACE if bounds.api == "3.0" else frozenset())
    features = base | (assumed if bounds.api == "3.0" else frozenset())
    return ProviderProfile(features, "native", "completion_only", limits)


def refuse_unsound_limits(bounds: FilesBounds, limits: Limits) -> None:
    """Limits the native service cannot honor are refused at `prepare`, never clamped."""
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
    """A version token: the ETag verbatim, bound to its key. Opaque to callers."""
    raw = json.dumps([key, etag], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def etag_of(key: str, version: str) -> str | None:
    """The native ETag a token names for this key, or `None` for a token of another key."""
    try:
        padded = version + "=" * (-len(version) % 4)
        found_key, tag = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError):
        return None
    return tag if found_key == key and isinstance(tag, str) and tag else None
