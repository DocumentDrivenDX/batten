"""The Unity Catalog Volumes provider: `ObjectStore` over the Files API, no SDK imported."""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import AsyncIterable, Callable, Sequence
from contextlib import AbstractAsyncContextManager

from batten.storage import (
    AbortReceipt,
    Absent,
    Any,
    Authority,
    Condition,
    DeleteReceipt,
    Digest,
    Limits,
    ListPage,
    ObjectInfo,
    PartPage,
    PartReceipt,
    ProviderProfile,
    ReadCondition,
    StorageError,
    UploadInfo,
    UploadRef,
    WriteReceipt,
)

from . import _cohort
from ._api import ActorAuthority, FilesApi, FilesSource
from ._cohort import refuse_unsound_limits, required
from ._core import Core
from ._journal import NoJournal, UploadJournal
from ._keys import check_root, segments
from ._listing import Listing
from ._reads import VolumeRead, open_read
from ._scope import Attempt, Scope
from ._uploads import Uploads
from ._writes import (
    Source,
    check_digest,
    delete_object,
    put_object,
    refuse_unsupported,
    stat_object,
)

MULTIPART = frozenset({"multipart_upload"})


class VolumesProvider:
    def __init__(
        self,
        source: FilesSource,
        root: str,
        limits: Limits,
        clock: Callable[[], float],
        journal: UploadJournal,
        assume: frozenset[str],
    ) -> None:
        self.profile: ProviderProfile = _cohort.profile(source.bounds, limits, assume)
        self._core = Core(
            source,
            check_root(root),
            limits,
            self.profile,
            clock,
            journal,
            asyncio.Semaphore(limits.max_active_transfers),
        )
        self._uploads = Uploads(self._core)
        self._listing = Listing(self._core)
        self._scopes: weakref.WeakSet[Scope] = weakref.WeakSet()

    @property
    def credential_mode(self) -> str:
        """Whose credential reaches the workspace: `person` or `app`."""
        return self._core.source.mode

    async def prepare(self) -> None:
        """Refuse limits the native service cannot honor. No request is sent."""
        refuse_unsound_limits(self._core.source.bounds, self._core.limits)
        self._core.ready = True

    def bind(self, authority: Authority) -> VolumesStore:
        core = self._core
        subject, kind = (
            (authority.subject, authority.kind)
            if isinstance(authority, ActorAuthority)
            else ("", "service")
        )

        async def resolve() -> FilesApi:
            api = await core.source.files_api(subject, kind)
            if api is None:
                raise StorageError("denied")
            return api

        scope = Scope(
            authority,
            core.limits.operation_timeout_ms,
            lambda: core.ready,
            core.semaphore,
            resolve,
        )
        self._scopes.add(scope)
        return VolumesStore(self, scope)

    async def aclose(self) -> None:
        self._core.ready = False
        for scope in tuple(self._scopes):
            await scope.close()


class VolumesStore:
    def __init__(self, provider: VolumesProvider, scope: Scope) -> None:
        self._provider, self._scope = provider, scope
        self._core = provider._core

    def open_read(
        self,
        key: str,
        *,
        offset: int = 0,
        length: int | None = None,
        condition: ReadCondition = Any(),
        expected_digest: Digest | None = None,
    ) -> AbstractAsyncContextManager[VolumeRead]:
        return open_read(
            self._core, self._scope, key, offset, length, condition, expected_digest
        )

    async def stat(self, key: str, *, condition: ReadCondition = Any()) -> ObjectInfo:
        features = required("read", condition)

        async def action(attempt: Attempt) -> ObjectInfo:
            refuse_unsupported(self._core, features)
            return await stat_object(self._core, self._scope, key, condition)

        return await self._scope.run("stat", key, action, features=features)

    async def write(
        self,
        key: str,
        source: bytes | AsyncIterable[bytes],
        *,
        condition: Condition = Absent(),
        expected_digest: Digest | None = None,
    ) -> WriteReceipt:
        features = required("write", condition, expected_digest)

        async def action(attempt: Attempt) -> WriteReceipt:
            return await self._write(
                key, source, condition, expected_digest, features, attempt
            )

        return await self._scope.run("write", key, action, features=features)

    async def _write(
        self,
        key: str,
        source: bytes | AsyncIterable[bytes],
        condition: Condition,
        expected: Digest | None,
        features: frozenset[str],
        attempt: Attempt,
    ) -> WriteReceipt:
        core, scope = self._core, self._scope
        refuse_unsupported(core, features)
        segments(key, core.limits)
        api = await scope.resolve()
        body = Source(source)
        most = min(core.limits.max_part_bytes, core.limits.max_object_bytes)
        data = await body.take(most + 1)
        if len(data) > core.limits.max_object_bytes:
            raise StorageError("limit_exceeded")  # before anything is sent
        if len(data) <= core.limits.max_part_bytes:
            verified = check_digest(data, expected)
            return await put_object(
                core, scope, api, key, data, condition, verified, attempt
            )
        if "multipart_upload" not in core.profile.features:
            raise StorageError("limit_exceeded")
        body.prepend(data)
        return await self._provider._uploads.write_stream(
            scope, api, key, body, condition, expected, attempt
        )

    async def delete(
        self, key: str, *, condition: ReadCondition = Any()
    ) -> DeleteReceipt:
        features = required("delete", condition)

        async def action(attempt: Attempt) -> DeleteReceipt:
            refuse_unsupported(self._core, features)
            segments(key, self._core.limits)
            return await delete_object(self._core, self._scope, key, condition)

        return await self._scope.run("delete", key, action, features=features)

    async def list(
        self,
        *,
        prefix: str = "",
        recursive: bool = False,
        detail: str = "keys",
        cursor: str | None = None,
        limit: int,
    ) -> ListPage:
        return await self._scope.run(
            "list",
            prefix,
            lambda a: self._provider._listing.list(
                self._scope, prefix, recursive, detail, cursor, limit
            ),
        )

    async def begin_upload(
        self,
        key: str,
        *,
        condition: Condition = Absent(),
        expected_digest: Digest | None = None,
    ) -> UploadInfo:
        features = required("write", condition, expected_digest) | MULTIPART

        async def action(attempt: Attempt) -> UploadInfo:
            refuse_unsupported(self._core, features)
            segments(key, self._core.limits)
            return await self._provider._uploads.begin(
                self._scope, key, condition, expected_digest
            )

        return await self._scope.run("write", key, action, features=features)

    async def upload_status(self, upload: UploadRef) -> UploadInfo:
        return await self._scope.run(
            "write",
            "",
            lambda a: self._provider._uploads.status(self._scope, upload),
            features=MULTIPART,
        )

    async def write_part(
        self,
        upload: UploadRef,
        part_number: int,
        source: bytes | AsyncIterable[bytes],
        *,
        expected_digest: Digest | None = None,
    ) -> PartReceipt:
        features = required("write", Any(), expected_digest) | MULTIPART

        async def action(attempt: Attempt) -> PartReceipt:
            refuse_unsupported(self._core, features)
            receipt = await self._provider._uploads.write_part(
                self._scope, upload, part_number, source, expected_digest
            )
            attempt.count("bytes_written", receipt.size_bytes)
            return receipt

        return await self._scope.run("write", "", action, features=features)

    async def list_parts(
        self, upload: UploadRef, *, cursor: str | None = None, limit: int
    ) -> PartPage:
        return await self._scope.run(
            "write",
            "",
            lambda a: self._provider._uploads.list_parts(
                self._scope, upload, cursor, limit
            ),
            features=MULTIPART,
        )

    async def complete_upload(
        self, upload: UploadRef, parts: Sequence[PartReceipt]
    ) -> WriteReceipt:
        return await self._scope.run(
            "write",
            "",
            lambda a: self._provider._uploads.complete(self._scope, upload, parts, a),
            features=MULTIPART,
        )

    async def abort_upload(self, upload: UploadRef) -> AbortReceipt:
        return await self._scope.run(
            "write",
            "",
            lambda a: self._provider._uploads.abort(self._scope, upload),
            features=MULTIPART,
        )

    async def aclose(self) -> None:
        try:
            await self._scope.close()
        finally:
            self._provider._scopes.discard(self._scope)


def create_provider(
    source: FilesSource,
    root: str,
    limits: Limits,
    *,
    clock: Callable[[], float] = time.time,
    journal: UploadJournal | None = None,
    assume_features: frozenset[str] = frozenset(),
) -> VolumesProvider:
    """`journal` defaults to none; a host that runs uploads should pass `VolumeJournal(root)`.
    `assume_features` claims features no workspace run has proven: for tests and probes only."""
    return VolumesProvider(
        source, root, limits, clock, journal or NoJournal(), assume_features
    )
