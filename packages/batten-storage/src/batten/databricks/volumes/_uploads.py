"""Multipart uploads: process-local sessions over native initiate, part, complete and abort.

A session belongs to the identity that began it. It is lost on restart and then raises
`upload_invalid`; `resumable_upload` is not claimed. What a crash can leave behind natively is
written to the journal so `sweep` can abort it."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from collections.abc import AsyncIterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from batten.storage import (
    AbortReceipt,
    Condition,
    Digest,
    Matches,
    ObjectInfo,
    PartPage,
    PartReceipt,
    StorageError,
    TransferVerification,
    UploadInfo,
    UploadRef,
    WriteReceipt,
)

from ._api import FilesApi, FilesResponse
from ._cohort import mint
from ._core import Core
from ._errors import drain, etag, refusal
from ._journal import Call, JournalEntry
from ._keys import file_path
from ._scope import CURRENT, Attempt, Scope
from ._writes import Source, check_digest, write_headers


@dataclass
class Part:
    number: int
    size: int
    etag: str
    token: str
    digest: Digest | None


@dataclass
class Session:
    id: str
    upload_id: str
    owner: str
    key: str
    path: str
    expires_at: float
    state: str = "open"
    parts: dict[int, Part] = field(default_factory=dict)
    unreconciled: set[int] = field(default_factory=set)
    receipt: WriteReceipt | None = None
    manifest: tuple[tuple[int, str], ...] = ()
    busy: set[int] = field(default_factory=set)
    completion_lost: bool = False  # complete() lost its answer; the outcome is unknown


def _stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(response: FilesResponse) -> dict[str, object]:
    try:
        found = json.loads(response.read(1 << 16) or b"{}")
    except ValueError:
        raise StorageError("io_failure") from None
    return found if isinstance(found, dict) else {}


async def native_begin(
    core: Core, scope: Scope, api: FilesApi, key: str, condition: Condition
) -> tuple[str, str]:
    """Open a native session and journal it; returns (path, native upload id)."""
    path = file_path(core.root, key, core.limits)
    await core.ensure_parent(scope, api, path)
    response = await scope.call(
        api,
        "POST",
        path,
        query={"action": "initiate-upload"},
        headers=write_headers(key, condition),
    )
    try:
        if not 200 <= response.status < 300:
            raise refusal(response.status, matches=isinstance(condition, Matches))
        upload_id = _json(response).get("upload_id")
    finally:
        drain(response)
    if not isinstance(upload_id, str) or not upload_id:
        raise StorageError("io_failure")
    return path, upload_id


async def native_part(
    scope: Scope, api: FilesApi, path: str, upload_id: str, number: int, data: bytes
) -> str:
    response = await scope.call(
        api,
        "PUT",
        path,
        query={"upload_id": upload_id, "part_number": str(number)},
        body=data,
    )
    try:
        if not 200 <= response.status < 300:
            raise refusal(response.status)
        return etag(response)
    finally:
        drain(response)


async def native_abort(scope: Scope, api: FilesApi, path: str, upload_id: str) -> bool:
    response = await scope.call(
        api, "POST", path, query={"action": "abort-upload", "upload_id": upload_id}
    )
    drain(response)
    return 200 <= response.status < 300 or response.status == 404


async def native_complete(
    scope: Scope,
    api: FilesApi,
    path: str,
    upload_id: str,
    parts: Sequence[tuple[int, str]],
    condition: Condition,
    key: str,
) -> str:
    body = json.dumps({"parts": [{"part_number": n, "etag": t} for n, t in parts]})
    response = await scope.call(
        api,
        "POST",
        path,
        query={"action": "complete-upload", "upload_id": upload_id},
        headers=write_headers(key, condition),
        body=body.encode(),
    )
    try:
        if not 200 <= response.status < 300:
            raise refusal(response.status, matches=isinstance(condition, Matches))
        return etag(response)
    finally:
        drain(response)


def token(session: str, number: int, tag: str) -> str:
    raw = json.dumps([session, number, tag], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Uploads:
    """The registry of open sessions and everything done to them."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.sessions: dict[str, Session] = {}
        self.conditions: dict[str, Condition] = {}

    def info(self, session: Session) -> UploadInfo:
        bounds = self.core.source.bounds
        state = session.state
        if state == "open" and self.core.clock() >= session.expires_at:
            state = "expired"
        return UploadInfo(
            UploadRef(session.id),
            state,
            bounds.min_part_bytes,
            self.core.limits.max_part_bytes,
            self.core.limits.max_parts,
            _stamp(session.expires_at),
            session.receipt,
        )

    def find(self, scope: Scope, upload: UploadRef) -> Session:
        session = self.sessions.get(upload.id)
        if session is None:
            raise StorageError("upload_invalid")
        if session.owner != scope.authority.identity:
            raise StorageError("denied")
        return session

    async def usable(self, scope: Scope, api: FilesApi, session: Session) -> Session:
        """An open, unexpired session; an expired one is aborted natively and refused."""
        if session.state != "open":
            raise StorageError("upload_invalid")
        if self.core.clock() >= session.expires_at:
            await self._expire(scope, api, session)
            raise StorageError("upload_expired")
        return session

    async def _expire(self, scope: Scope, api: FilesApi, session: Session) -> None:
        session.state = "expired"
        try:
            if await native_abort(scope, api, session.path, session.upload_id):
                await self.core.journal.forget(self._call(scope, api), session.id)
        except StorageError:
            pass

    def _call(self, scope: Scope, api: FilesApi) -> Call:
        async def call(
            method: str, path: str, body: bytes | None = None
        ) -> FilesResponse:
            return await scope.call(api, method, path, body=body)

        return call

    def _make_room(self) -> None:
        limits = self.core.limits
        live = [s for s in self.sessions.values() if s.state in {"open", "completing"}]
        if len(live) >= limits.max_active_uploads:
            raise StorageError("limit_exceeded")
        ended = [
            s for s in self.sessions.values() if s.state not in {"open", "completing"}
        ]
        for stale in ended[: max(0, len(ended) - limits.max_retained_uploads + 1)]:
            del self.sessions[stale.id]

    async def begin(
        self, scope: Scope, key: str, condition: Condition, digest: Digest | None
    ) -> UploadInfo:
        if digest is not None:
            raise StorageError("unsupported")
        self._make_room()
        api = await scope.resolve()
        path, upload_id = await native_begin(self.core, scope, api, key, condition)
        session = Session(
            uuid.uuid4().hex,
            upload_id,
            scope.authority.identity,
            key,
            path,
            self.core.clock() + self.core.limits.upload_ttl_seconds,
        )
        self.conditions[session.id] = condition
        entry = JournalEntry(
            session.id, upload_id, path, session.expires_at, self.core.source.mode
        )
        try:
            await self.core.journal.record(self._call(scope, api), entry)
        except BaseException:
            await native_abort(scope, api, path, upload_id)
            raise
        self.sessions[session.id] = session
        return self.info(session)

    async def status(self, scope: Scope, upload: UploadRef) -> UploadInfo:
        return self.info(self.find(scope, upload))

    async def write_part(
        self,
        scope: Scope,
        upload: UploadRef,
        number: int,
        source: bytes | AsyncIterable[bytes],
        expected: Digest | None,
    ) -> PartReceipt:
        limits = self.core.limits
        session = self.find(scope, upload)
        if not 1 <= number <= limits.max_parts:
            raise StorageError("invalid_request")
        if number in session.busy:
            raise StorageError("upload_conflict")
        if len(session.busy) >= limits.max_parallel_parts:
            raise StorageError("limit_exceeded")
        session.busy.add(number)  # claimed before any await; one writer per part number
        try:
            api = await scope.resolve()
            await self.usable(scope, api, session)  # the state may have changed
            body = Source(source)
            data = await body.take(limits.max_part_bytes + 1)
            if not data or len(data) > limits.max_part_bytes:
                raise StorageError("limit_exceeded" if data else "invalid_request")
            verified = check_digest(data, expected)
            session.unreconciled.add(number)
            tag = await native_part(
                scope, api, session.path, session.upload_id, number, data
            )
            session.unreconciled.discard(number)
        finally:
            session.busy.discard(number)
        digest = verified.digest if verified else None
        part = Part(number, len(data), tag, token(session.id, number, tag), digest)
        session.parts[number] = part
        return PartReceipt(upload, number, part.size, part.token, digest)

    async def list_parts(
        self, scope: Scope, upload: UploadRef, cursor: str | None, limit: int
    ) -> PartPage:
        session = self.find(scope, upload)
        if not 0 < limit <= self.core.limits.max_page_items:
            raise StorageError("invalid_request")
        after = 0
        if cursor is not None:
            if not cursor.isdigit():
                raise StorageError("cursor_invalid")
            after = int(cursor)
        later = [n for n in sorted(session.parts) if n > after]
        page = later[:limit]
        items = tuple(
            PartReceipt(
                upload,
                n,
                session.parts[n].size,
                session.parts[n].token,
                session.parts[n].digest,
            )
            for n in page
        )
        return PartPage(items, str(page[-1]) if len(later) > limit else None)

    def _manifest(
        self, session: Session, parts: Sequence[PartReceipt]
    ) -> tuple[tuple[int, str], ...]:
        numbers = [p.part_number for p in parts]
        if (
            not parts
            or numbers != sorted(set(numbers))
            or set(numbers) != set(session.parts)
            or session.unreconciled
        ):
            raise StorageError("upload_conflict")
        for given in parts:
            held = session.parts[given.part_number]
            if (
                given.upload != UploadRef(session.id)
                or given.token != held.token
                or given.size_bytes != held.size
            ):
                raise StorageError("upload_conflict")
        return tuple((n, session.parts[n].etag) for n in numbers)

    async def complete(
        self,
        scope: Scope,
        upload: UploadRef,
        parts: Sequence[PartReceipt],
        attempt: Attempt,
    ) -> WriteReceipt:
        session = self.find(scope, upload)
        manifest = self._manifest(session, parts)
        if session.state == "complete" and session.receipt is not None:
            if manifest != session.manifest:
                raise StorageError("upload_conflict")
            return session.receipt
        api = await scope.resolve()
        await self.usable(scope, api, session)
        sizes = [session.parts[n].size for n, _ in manifest]
        total = sum(sizes)
        bounds = self.core.source.bounds
        if total > self.core.limits.max_object_bytes:
            raise StorageError("limit_exceeded")
        if any(size < bounds.min_part_bytes for size in sizes[:-1]):
            raise StorageError("invalid_request")
        session.state = "completing"
        try:
            tag = await native_complete(
                scope,
                api,
                session.path,
                session.upload_id,
                manifest,
                self.conditions[session.id],
                session.key,
            )
        except StorageError as error:
            session.completion_lost = error.effect == "unknown"
            session.state = "unknown" if session.completion_lost else "open"
            raise
        except BaseException:
            # A cancellation or a spent deadline may reach the call before the service
            # saw it: only a started request counts as unknown, otherwise open again.
            begun = CURRENT.get()
            session.completion_lost = begun is not None and begun.effect == "unknown"
            session.state = "unknown" if session.completion_lost else "open"
            raise
        info = ObjectInfo(session.key, total, None, mint(session.key, tag), "content")
        session.receipt = WriteReceipt(info)
        session.manifest, session.state = manifest, "complete"
        attempt.count("bytes_written", 0)
        await self.core.journal.forget(self._call(scope, api), session.id)
        return session.receipt

    async def abort(self, scope: Scope, upload: UploadRef) -> AbortReceipt:
        session = self.find(scope, upload)
        api = await scope.resolve()
        if session.state == "complete":
            return AbortReceipt("already_complete")
        if session.state in {"aborted", "expired"}:
            return AbortReceipt("already_aborted")
        if session.state == "completing" or session.completion_lost:
            return AbortReceipt("unknown")  # a completion may yet land; never race it
        session.state = "aborting"
        try:
            gone = await native_abort(scope, api, session.path, session.upload_id)
        except StorageError:
            session.state = "unknown"
            raise
        if not gone:
            session.state = "unknown"
            return AbortReceipt("unknown")
        session.state = "aborted"
        await self.core.journal.forget(self._call(scope, api), session.id)
        return AbortReceipt("aborted")

    async def write_stream(
        self,
        scope: Scope,
        api: FilesApi,
        key: str,
        body: Source,
        condition: Condition,
        expected: Digest | None,
        attempt: Attempt,
    ) -> WriteReceipt:
        """A body too big for one request: stage parts, check the digest, then publish."""
        limits = self.core.limits
        path, upload_id = await native_begin(self.core, scope, api, key, condition)
        entry = JournalEntry(
            uuid.uuid4().hex,
            upload_id,
            path,
            self.core.clock() + limits.upload_ttl_seconds,
            self.core.source.mode,
        )
        try:
            await self.core.journal.record(self._call(scope, api), entry)
            manifest, total, found = await self._stage(
                scope, api, path, upload_id, body, expected, attempt
            )
        except BaseException:
            # Staged parts are not in the object namespace: nothing was published.
            attempt.effect = "none"
            await self._abandon(scope, api, path, upload_id, entry.id)
            raise
        try:
            tag = await native_complete(
                scope, api, path, upload_id, manifest, condition, key
            )
        except StorageError as error:
            if error.effect != "unknown":
                await self._abandon(scope, api, path, upload_id, entry.id)
            raise
        info = ObjectInfo(key, total, None, mint(key, tag), "content")
        await self.core.journal.forget(self._call(scope, api), entry.id)
        verification = TransferVerification(found, "source") if expected else None
        return WriteReceipt(info, verification)

    async def _stage(
        self,
        scope: Scope,
        api: FilesApi,
        path: str,
        upload_id: str,
        body: Source,
        expected: Digest | None,
        attempt: Attempt,
    ) -> tuple[list[tuple[int, str]], int, Digest]:
        limits = self.core.limits
        hasher, manifest, total, number = hashlib.sha256(), [], 0, 0
        while not await body.empty():
            number += 1
            data = await body.take(limits.max_part_bytes)
            total += len(data)
            if number > limits.max_parts or total > limits.max_object_bytes:
                raise StorageError("limit_exceeded")
            hasher.update(data)
            tag = await native_part(scope, api, path, upload_id, number, data)
            manifest.append((number, tag))
            attempt.count("bytes_written", len(data))
        found = Digest("sha256", hasher.hexdigest())
        if expected is not None and found != expected:
            raise StorageError("integrity_mismatch")
        attempt.effect = "none"
        return manifest, total, found

    async def _abandon(
        self, scope: Scope, api: FilesApi, path: str, upload_id: str, entry_id: str
    ) -> None:
        """Abort what a failed write staged; a failure leaves the journal record for `sweep`."""
        attempt = CURRENT.get()
        saved = attempt.effect if attempt else "none"
        try:
            if await native_abort(scope, api, path, upload_id):
                await self.core.journal.forget(self._call(scope, api), entry_id)
        except Exception:
            return
        finally:
            if attempt is not None:
                attempt.effect = saved
