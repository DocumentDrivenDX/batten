"""Object key to native path: percent-encode once, never decode, refuse every alias."""

from __future__ import annotations

import re
from urllib.parse import quote

from batten.storage import ASSIGNED_NAMESPACE, Limits, StorageError

RESERVED = ".batten-uploads"
ROOT = re.compile(r"/Volumes/[^/]+/[^/]+/[^/]+(/[^/]+)*")
_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f\\]")


def check_root(root: str) -> str:
    """A volume root: `/Volumes/<catalog>/<schema>/<volume>[/dir...]`, no dot segments."""
    parts = root.split("/")[1:]
    if (
        not ROOT.fullmatch(root)
        or any(p in {"", ".", "..", ASSIGNED_NAMESPACE} for p in parts)
        or _FORBIDDEN.search(root)
    ):
        raise StorageError("invalid_request")
    return root


def segments(key: str, limits: Limits) -> list[str]:
    """The key's segments, or `invalid_key`. Nothing here depends on the native service."""
    try:
        size = len(key.encode())
    except UnicodeError:
        raise StorageError("invalid_key") from None
    parts = key.split("/")
    if (
        not key
        or size > limits.max_key_bytes
        or len(parts) > limits.max_depth + 1
        or any(p in {"", ".", ".."} or p == RESERVED for p in parts)
        or ":" in key
        or _FORBIDDEN.search(key)
    ):
        raise StorageError("invalid_key")
    return parts


def encode(root: str, parts: list[str]) -> str:
    return "/".join([quote(root, safe="/"), *(quote(p, safe="") for p in parts)])


def file_path(root: str, key: str, limits: Limits) -> str:
    return "files" + encode(root, segments(key, limits))


def directory_path(root: str, prefix: str, limits: Limits) -> str:
    """`prefix` is empty or a valid key plus `/`."""
    if prefix and not prefix.endswith("/"):
        raise StorageError("invalid_key")
    return "directories" + encode(root, segments(prefix[:-1], limits) if prefix else [])


def parent(path: str) -> str | None:
    """The `directories/...` path of a file path's parent, below the root only."""
    head, _, _ = path.rpartition("/")
    return "directories" + head.removeprefix("files") if head else None
