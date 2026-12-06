"""Reads: ranges pinned to the first ETag, resumed on a broken stream, digests over what arrived."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime

from batten.storage import (
    Digest,
    Matches,
    ObjectInfo,
    ReadCondition,
    ReadSelection,
    StorageError,
    TransferVerification,
)

from ._api import FilesApi, FilesResponse
from ._cohort import etag_of, mint, required
from ._core import Core
from ._errors import drain, refusal
from ._keys import file_path
from ._scope import CURRENT, Scope

_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")


def modified(response: FilesResponse) -> str | None:
    value = response.headers.get("last-modified")
    try:
        parsed = parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pin(key: str, condition: ReadCondition) -> dict[str, str]:
    if isinstance(condition, Matches):
        tag = etag_of(key, condition.version or "")
        if tag is None:
            raise StorageError("precondition_failed")
        return {"If-Match": tag}
    return {}


def info_of(key: str, size: int, response: FilesResponse) -> ObjectInfo:
    tag = response.headers.get("etag")
    return ObjectInfo(
        key,
        size,
        modified(response),
        mint(key, tag) if tag else None,
        "content" if tag else None,
    )


class VolumeRead:
    """An open object stream. `info` and `selection` are known before the first byte."""

    def __init__(
        self,
        core: Core,
        scope: Scope,
        api: FilesApi,
        path: str,
        info: ObjectInfo,
        selection: ReadSelection,
        response: FilesResponse | None,
        etag: str | None,
        expected: Digest | None,
    ) -> None:
        self.info, self.selection, self.verification = info, selection, None
        self._core, self._scope, self._api, self._path = core, scope, api, path
        self._response, self._etag, self._expected = response, etag, expected
        self._position = selection.offset
        self._end = selection.offset + selection.length
        self._hash = hashlib.sha256()
        self._resumes = 0

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self

    async def __anext__(self) -> bytes:
        if self._position >= self._end:
            self._finish()
            raise StopAsyncIteration
        key = self.info.key
        await self._scope.authorize("read", key)
        attempt = CURRENT.get()
        if attempt is not None:
            attempt.renew(self._scope.timeout)
        size = min(self._core.limits.max_chunk_bytes, self._end - self._position)
        chunk = await self._pull(size)
        self._position += len(chunk)
        self._hash.update(chunk)
        if attempt is not None:
            attempt.count("bytes_read", len(chunk))
        return chunk

    def _finish(self) -> None:
        digest = Digest("sha256", self._hash.hexdigest())
        if self._expected is not None and digest != self._expected:
            raise StorageError("integrity_mismatch")
        if self._expected is not None:
            self.verification = TransferVerification(digest, "delivered")

    async def _pull(self, size: int) -> bytes:
        while True:
            response = self._response
            if response is not None:
                try:
                    chunk = await self._read(response, size)
                except OSError:
                    chunk = b""
                if chunk:
                    return chunk
            await self._resume()

    async def _read(self, response: FilesResponse, size: int) -> bytes:
        async with self._scope.semaphore:
            task = asyncio.ensure_future(asyncio.to_thread(response.read, size))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.wait({task})
                if not task.cancelled():
                    task.exception()
                raise

    async def _resume(self) -> None:
        """A broken stream restarts at the byte already delivered, pinned to the first ETag."""
        self._resumes += 1
        if self._resumes > self._core.limits.max_retry_attempts or self._etag is None:
            raise StorageError("io_failure")
        if self._response is not None:
            drain(self._response)
            self._response = None
        attempt = CURRENT.get()
        if attempt is not None:
            attempt.count("retry_attempts")
        headers = {
            "Range": f"bytes={self._position}-{self._end - 1}",
            "If-Match": self._etag,
        }
        response = await self._core.idempotent(
            self._scope, self._api, "GET", self._path, headers=headers
        )
        if response.status != 206:
            drain(response)
            raise (
                refusal(response.status, matches=True)
                if response.status in {404, 412}
                else StorageError("io_failure")
            )
        self._response = response

    async def aclose(self) -> None:
        if self._response is not None:
            drain(self._response)
            self._response = None


async def _head(
    core: Core,
    scope: Scope,
    api: FilesApi,
    path: str,
    headers: dict[str, str],
    matches: bool,
) -> FilesResponse:
    response = await core.idempotent(scope, api, "HEAD", path, headers=headers)
    if response.status != 200:
        drain(response)
        raise refusal(response.status, matches=matches)
    return response


def _size(response: FilesResponse) -> int:
    try:
        return int(response.headers.get("content-length", ""))
    except ValueError:
        raise StorageError("io_failure") from None


async def _open(
    core: Core,
    scope: Scope,
    api: FilesApi,
    key: str,
    offset: int,
    length: int | None,
    condition: ReadCondition,
    expected: Digest | None,
) -> VolumeRead:
    path = file_path(core.root, key, core.limits)
    headers = pin(key, condition)
    matches = isinstance(condition, Matches)
    ranged = offset != 0 or length is not None
    if length == 0:
        head = await _head(core, scope, api, path, headers, matches)
        return _empty(core, scope, api, path, key, offset, head, expected)
    if ranged:
        end = "" if length is None else str(offset + length - 1)
        headers = {**headers, "Range": f"bytes={offset}-{end}"}
    response = await core.idempotent(scope, api, "GET", path, headers=headers)
    status = response.status
    if status == 416:
        drain(response)
        head = await _head(core, scope, api, path, pin(key, condition), matches)
        return _empty(core, scope, api, path, key, offset, head, expected)
    if (
        status != (206 if ranged else 200)
        or response.headers.get("content-encoding", "identity") != "identity"
    ):
        drain(response)
        raise (
            refusal(status, matches=matches)
            if status >= 300
            else StorageError("io_failure")
        )
    return _stream(core, scope, api, path, key, offset, ranged, response, expected)


def _empty(
    core: Core,
    scope: Scope,
    api: FilesApi,
    path: str,
    key: str,
    offset: int,
    head: FilesResponse,
    expected: Digest | None,
) -> VolumeRead:
    size = _size(head)
    info = info_of(key, size, head)
    drain(head)
    if offset > size:
        raise StorageError("range_not_satisfiable")
    selection = ReadSelection(offset, 0, size)
    return VolumeRead(core, scope, api, path, info, selection, None, None, expected)


def _stream(
    core: Core,
    scope: Scope,
    api: FilesApi,
    path: str,
    key: str,
    offset: int,
    ranged: bool,
    response: FilesResponse,
    expected: Digest | None,
) -> VolumeRead:
    delivered = _size(response)
    if ranged:
        match = _RANGE.fullmatch(response.headers.get("content-range", ""))
        if match is None or int(match[1]) != offset:
            drain(response)
            raise StorageError("io_failure")
        total = int(match[3])
        if int(match[2]) - int(match[1]) + 1 != delivered:
            drain(response)
            raise StorageError("io_failure")
    else:
        total = delivered
    info = info_of(key, total, response)
    selection = ReadSelection(offset, delivered, total)
    tag = response.headers.get("etag")
    return VolumeRead(core, scope, api, path, info, selection, response, tag, expected)


@asynccontextmanager
async def open_read(
    core: Core,
    scope: Scope,
    key: str,
    offset: int,
    length: int | None,
    condition: ReadCondition,
    expected: Digest | None,
) -> AsyncGenerator[VolumeRead]:
    ranged = offset != 0 or length is not None
    features = required("read", condition, expected, ranged)
    async with scope.session("read", key, features):
        if offset < 0 or (length is not None and length < 0):
            raise StorageError("invalid_request")
        unsupported = features - core.profile.features
        if unsupported:
            raise StorageError("unsupported")
        api = await scope.resolve()
        stream = await _open(core, scope, api, key, offset, length, condition, expected)
        try:
            yield stream
        finally:
            await stream.aclose()


__all__ = ["VolumeRead", "open_read"]
