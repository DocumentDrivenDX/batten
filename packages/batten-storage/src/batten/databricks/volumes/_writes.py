"""Writes, stat and delete: conditions become native headers, mutations are never retried."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterable, AsyncIterator

from batten.storage import (
    Absent,
    Condition,
    DeleteReceipt,
    Digest,
    Matches,
    ObjectInfo,
    ReadCondition,
    StorageError,
    TransferVerification,
    WriteReceipt,
)

from ._api import FilesApi
from ._cohort import etag_of, mint, required
from ._core import Core
from ._errors import drain, etag, refusal
from ._keys import file_path
from ._reads import info_of, pin
from ._scope import Attempt, Scope


def write_headers(key: str, condition: Condition) -> dict[str, str]:
    if isinstance(condition, Absent):
        return {"If-None-Match": "*"}
    if isinstance(condition, Matches):
        return pin(key, condition)
    return {}


def refuse_unsupported(core: Core, features: frozenset[str]) -> None:
    if features - core.profile.features:
        raise StorageError("unsupported")


class Source:
    """A write body read in bounded pieces: bytes, or an async iterable of chunks."""

    def __init__(self, source: bytes | AsyncIterable[bytes]) -> None:
        self._buffer = bytearray()
        self._chunks: AsyncIterator[bytes] | None = None
        if isinstance(source, (bytes, bytearray)):
            self._buffer += source
        else:
            self._chunks = source.__aiter__()

    async def _fill(self, size: int) -> None:
        while self._chunks is not None and len(self._buffer) < size:
            try:
                self._buffer += await self._chunks.__anext__()
            except StopAsyncIteration:
                self._chunks = None

    def prepend(self, data: bytes) -> None:
        self._buffer[:0] = data

    async def take(self, size: int) -> bytes:
        await self._fill(size)
        data = bytes(self._buffer[:size])
        del self._buffer[:size]
        return data

    async def empty(self) -> bool:
        await self._fill(1)
        return not self._buffer


def check_digest(data: bytes, expected: Digest | None) -> TransferVerification | None:
    if expected is None:
        return None
    found = Digest("sha256", hashlib.sha256(data).hexdigest())
    if found != expected:
        raise StorageError("integrity_mismatch")
    return TransferVerification(found, "source")


async def put_object(
    core: Core,
    scope: Scope,
    api: FilesApi,
    key: str,
    data: bytes,
    condition: Condition,
    verification: TransferVerification | None,
    attempt: Attempt,
) -> WriteReceipt:
    path = file_path(core.root, key, core.limits)
    headers = write_headers(key, condition)
    await core.ensure_parent(scope, api, path)
    query = {"overwrite": "true"} if not headers else None
    response = await scope.call(
        api, "PUT", path, query=query, headers=headers, body=data
    )
    try:
        if not 200 <= response.status < 300:
            raise refusal(response.status, matches=isinstance(condition, Matches))
        # 3.0 names the version it wrote; a missing ETag there is a failure. 2.0 never sends
        # one (probed on a workspace), so a write returns no version and no validator.
        tag = (
            etag(response) if api.bounds.api == "3.0" else response.headers.get("etag")
        )
    finally:
        drain(response)
    attempt.count("bytes_written", len(data))
    info = ObjectInfo(
        key,
        len(data),
        None,
        mint(key, tag) if tag else None,
        "content" if tag else None,
    )
    return WriteReceipt(info, verification)


async def stat_object(
    core: Core, scope: Scope, key: str, condition: ReadCondition
) -> ObjectInfo:
    api = await scope.resolve()
    path = file_path(core.root, key, core.limits)
    response = await core.idempotent(
        scope, api, "HEAD", path, headers=pin(key, condition)
    )
    try:
        if response.status != 200:
            raise refusal(response.status, matches=isinstance(condition, Matches))
        try:
            size = int(response.headers.get("content-length", ""))
        except ValueError:
            raise StorageError("io_failure") from None
        return info_of(key, size, response)
    finally:
        drain(response)


async def delete_object(
    core: Core, scope: Scope, key: str, condition: ReadCondition
) -> DeleteReceipt:
    """`If-Match: *` makes a missing file a 404, which a bare DELETE (204 either way) cannot."""
    api = await scope.resolve()
    path = file_path(core.root, key, core.limits)
    headers = pin(key, condition) or {"If-Match": "*"}
    response = await scope.call(api, "DELETE", path, headers=headers)
    try:
        if 200 <= response.status < 300:
            return DeleteReceipt("deleted")
        if response.status == 404 and not isinstance(condition, Matches):
            return DeleteReceipt("absent")
        raise refusal(response.status, matches=isinstance(condition, Matches))
    finally:
        drain(response)


__all__ = [
    "check_digest",
    "Source",
    "delete_object",
    "put_object",
    "refuse_unsupported",
    "required",
    "stat_object",
    "etag_of",
]
