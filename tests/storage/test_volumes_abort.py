from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace

import pytest
from batten.databricks.volumes import (
    AppSource,
    FilesApi,
    FilesBounds,
    FilesResponse,
    FilesSource,
    VolumeJournal,
    VolumesProvider,
    create_provider,
)
from batten.databricks.volumes.fake import FakeFilesApi, FakeResponse, Switches
from batten.storage import Any, Limits, ObjectInfo, StorageError
from conftest import ASSUMED, ROOT, Clock, Grant


class SlowSource:
    mode = "app"

    def __init__(self, api: FilesApi, pause: float) -> None:
        self._api, self._pause = api, pause

    @property
    def bounds(self) -> FilesBounds:
        return self._api.bounds

    async def files_api(self, subject: str, kind: str) -> FilesApi | None:
        await asyncio.sleep(self._pause)
        return self._api


class HeldApi:
    def __init__(self, inner: FakeFilesApi) -> None:
        self._inner = inner
        self.gate = threading.Event()
        self.pinned: list[str] = []

    @property
    def bounds(self) -> FilesBounds:
        return self._inner.bounds

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> FilesResponse:
        if method == "HEAD" and path.endswith("/warm") and not self.gate.is_set():
            self.pinned.append(path)
            self.gate.wait(timeout=10)
        return self._inner.request(
            method, path, query=query, headers=headers, body=body, timeout=timeout
        )


class AnswerApi:
    def __init__(self, inner: FakeFilesApi, status: int) -> None:
        self._inner, self._status = inner, status

    @property
    def bounds(self) -> FilesBounds:
        return self._inner.bounds

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> FilesResponse:
        answer = self._inner.request(
            method, path, query=query, headers=headers, body=body, timeout=timeout
        )
        if (query or {}).get("action") == "complete-upload":
            return FakeResponse(self._status)
        return answer


def make(
    fake: FakeFilesApi, limits: Limits, source: FilesSource | None = None
) -> VolumesProvider:
    return create_provider(
        source or AppSource(fake),
        ROOT,
        limits,
        clock=Clock(),
        journal=VolumeJournal(ROOT),
        assume_features=ASSUMED,
    )


def sent(fake: FakeFilesApi, action: str) -> int:
    return sum(1 for r in fake.requests if r.query.get("action") == action)


def journaled(fake: FakeFilesApi) -> int:
    return sum(1 for path in fake.files if ".batten-uploads" in path)


async def test_an_abort_during_completion_reports_unknown_and_lets_it_finish(
    limits: Limits,
) -> None:
    """CONTRACT-006: complete and abort are serialized; an abort mid-completion says unknown."""
    fake = FakeFilesApi(switches=Switches(latency=0.2))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("meeting")
    part = await store.write_part(session.upload, 1, b"x")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):
        if sent(fake, "complete-upload"):
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the completion never reached the service")
    receipt = await store.abort_upload(session.upload)
    assert receipt.outcome == "unknown"
    assert sent(fake, "abort-upload") == 0
    done = await finishing
    assert done.info.size_bytes == 1
    assert (await store.stat("meeting")).size_bytes == 1
    await provider.aclose()


async def test_an_abort_after_a_lost_completion_response_reports_unknown(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("lost")
    part = await store.write_part(session.upload, 1, b"body")
    fake.switches.drop_response_after_commit = 1
    with pytest.raises(StorageError) as lost:
        await store.complete_upload(session.upload, [part])
    assert lost.value.effect == "unknown"
    receipt = await store.abort_upload(session.upload)
    assert receipt.outcome == "unknown"
    assert sent(fake, "abort-upload") == 0
    assert (await store.upload_status(session.upload)).state == "unknown"
    assert (await store.stat("lost")).size_bytes == 4
    await provider.aclose()


async def test_an_abort_retry_after_a_failed_abort_still_reaches_the_service(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("retry")
    fake.switches.rate_limit_after = len(fake.requests)
    first = await store.abort_upload(session.upload)
    assert first.outcome == "unknown"
    assert (await store.upload_status(session.upload)).state == "unknown"
    fake.switches.rate_limit_after = None
    second = await store.abort_upload(session.upload)
    assert second.outcome == "aborted"
    assert sent(fake, "abort-upload") == 2
    assert not fake.uploads
    await provider.aclose()


async def test_a_completion_cancelled_before_the_request_leaves_the_session_open(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    held = HeldApi(fake)
    provider = make(fake, limits, source=AppSource(held))
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("warm", b"warm")
    session = await store.begin_upload("parked")
    part = await store.write_part(session.upload, 1, b"x")
    readers = [
        asyncio.create_task(store.stat("warm"))
        for _ in range(limits.max_active_transfers)
    ]
    for _ in range(400):
        if len(held.pinned) >= limits.max_active_transfers:
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("no reader reached the service")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):
        if (await store.upload_status(session.upload)).state == "completing":
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the completion never started")
    try:
        finishing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await finishing
        assert (await store.upload_status(session.upload)).state == "open"
        assert sent(fake, "complete-upload") == 0
    finally:
        held.gate.set()
    await asyncio.gather(*readers)
    done = await store.complete_upload(session.upload, [part])
    assert done.info.size_bytes == 1
    assert (await store.stat("parked")).size_bytes == 1
    await provider.aclose()


async def test_a_completion_landing_during_resolve_wins_over_an_abort(
    limits: Limits,
) -> None:
    fake = FakeFilesApi(switches=Switches(latency=0.1))
    provider = make(fake, limits, source=SlowSource(fake, 0.4))
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("landing")
    part = await store.write_part(session.upload, 1, b"x")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):
        if sent(fake, "complete-upload"):
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the completion never reached the service")
    receipt = await store.abort_upload(session.upload)
    assert receipt.outcome == "already_complete"
    assert sent(fake, "abort-upload") == 0
    done = await finishing
    assert done.info.size_bytes == 1
    assert (await store.stat("landing")).size_bytes == 1
    await provider.aclose()


@pytest.mark.parametrize("status", [500, 502, 503, 504, 200])
async def test_an_abort_after_an_indefinite_completion_answer_reports_unknown(
    limits: Limits, status: int
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits, source=AppSource(AnswerApi(fake, status)))
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("answered")
    part = await store.write_part(session.upload, 1, b"body")
    with pytest.raises(StorageError) as failed:
        await store.complete_upload(session.upload, [part])
    assert failed.value.effect == "unknown"
    assert (await store.upload_status(session.upload)).state == "unknown"
    assert (await store.abort_upload(session.upload)).outcome == "unknown"
    assert sent(fake, "abort-upload") == 0
    assert (await store.stat("answered")).size_bytes == 4
    await provider.aclose()


async def test_a_completion_cancelled_after_dispatch_is_unknown(limits: Limits) -> None:
    fake = FakeFilesApi(switches=Switches(latency=0.2))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("cancelled")
    part = await store.write_part(session.upload, 1, b"x")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):
        if sent(fake, "complete-upload"):
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the completion never reached the service")
    finishing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finishing
    assert (await store.upload_status(session.upload)).state == "unknown"
    assert (await store.abort_upload(session.upload)).outcome == "unknown"
    assert sent(fake, "abort-upload") == 0
    await provider.aclose()


@pytest.mark.parametrize("status", [500, 503, 200])
async def test_a_streamed_write_with_an_indefinite_completion_answer_is_not_aborted(
    limits: Limits, status: int
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits, source=AppSource(AnswerApi(fake, status)))
    await provider.prepare()
    store = provider.bind(Grant())
    size = limits.max_part_bytes + 1
    with pytest.raises(StorageError) as failed:
        await store.write("streamed", bytes(size), condition=Any())
    assert failed.value.effect == "unknown"
    assert sent(fake, "complete-upload") == 1
    assert sent(fake, "abort-upload") == 0
    assert (await store.stat("streamed")).size_bytes == size
    assert journaled(fake) == 1
    await provider.aclose()


async def test_a_refused_streamed_write_abandons_its_upload(limits: Limits) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("taken", b"first")
    with pytest.raises(StorageError) as refused:
        await store.write("taken", bytes(limits.max_part_bytes + 1))
    assert (refused.value.code, refused.value.effect) == ("precondition_failed", "none")
    assert sent(fake, "complete-upload") == 1
    assert sent(fake, "abort-upload") == 1
    assert not fake.uploads
    assert journaled(fake) == 0
    await provider.aclose()


async def test_a_streamed_write_cancelled_before_its_completion_is_abandoned(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    held = HeldApi(fake)
    provider = make(fake, limits, source=AppSource(held))
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("warm", b"warm")
    staged, resume, ended = (asyncio.Event() for _ in range(3))

    async def body() -> AsyncIterator[bytes]:
        yield bytes(2 * limits.max_part_bytes)
        staged.set()
        await resume.wait()
        ended.set()

    writing = asyncio.create_task(store.write("streamed", body(), condition=Any()))
    await asyncio.wait_for(staged.wait(), 10)
    readers = [
        asyncio.create_task(store.stat("warm"))
        for _ in range(limits.max_active_transfers)
    ]
    try:
        for _ in range(400):
            if len(held.pinned) >= limits.max_active_transfers:
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("no reader reached the service")
        resume.set()
        await asyncio.wait_for(ended.wait(), 10)
        writing.cancel()
    finally:
        held.gate.set()
    with pytest.raises(asyncio.CancelledError):
        await writing
    await asyncio.gather(*readers)
    assert sent(fake, "complete-upload") == 0
    assert sent(fake, "abort-upload") == 1
    assert not fake.uploads
    assert journaled(fake) == 0
    await provider.aclose()


async def test_a_streamed_write_timed_out_before_its_completion_is_abandoned(
    limits: Limits,
) -> None:
    fake = FakeFilesApi()
    held = HeldApi(fake)
    limits = replace(limits, operation_timeout_ms=1000)
    provider = make(fake, limits, source=AppSource(held))
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("warm", b"warm")
    readers: list[asyncio.Task[ObjectInfo]] = []
    staged = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield bytes(2 * limits.max_part_bytes)
        readers.extend(
            asyncio.create_task(store.stat("warm"))
            for _ in range(limits.max_active_transfers)
        )
        staged.set()
        while len(held.pinned) < limits.max_active_transfers:
            await asyncio.sleep(0.005)

    writing = asyncio.create_task(store.write("streamed", body(), condition=Any()))
    try:
        await asyncio.wait_for(staged.wait(), 10)
        with pytest.raises(StorageError, match="timeout"):
            await store.stat("later")
    finally:
        held.gate.set()
    with pytest.raises(StorageError) as expired:
        await writing
    await asyncio.gather(*readers, return_exceptions=True)
    assert (expired.value.code, expired.value.effect) == ("timeout", "none")
    assert sent(fake, "complete-upload") == 0
    assert sent(fake, "abort-upload") == 1
    assert not fake.uploads
    assert journaled(fake) == 0
    await provider.aclose()


async def test_a_completion_is_refused_while_a_part_is_being_written(
    limits: Limits,
) -> None:
    """CONTRACT-006: during completion no part may change."""
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("rewritten")
    first = await store.write_part(session.upload, 1, b"first")
    reading, resume = asyncio.Event(), asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        reading.set()
        await resume.wait()
        yield b"replacement"

    writing = asyncio.create_task(store.write_part(session.upload, 1, body()))
    try:
        await asyncio.wait_for(reading.wait(), 10)
        with pytest.raises(StorageError, match="upload_conflict"):
            await store.complete_upload(session.upload, [first])
        assert sent(fake, "complete-upload") == 0
        assert (await store.upload_status(session.upload)).state == "open"
    finally:
        resume.set()
    second = await writing
    done = await store.complete_upload(session.upload, [second])
    assert done.info.size_bytes == len(b"replacement")
    await provider.aclose()


async def test_a_part_replaced_while_completion_resolves_makes_its_receipt_stale(
    limits: Limits, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeFilesApi()
    source = SlowSource(fake, 0)
    resolving, resume = asyncio.Event(), asyncio.Event()

    async def held(subject: str, kind: str) -> FilesApi | None:
        resolving.set()
        await resume.wait()
        return fake

    provider = make(fake, limits, source=source)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("replaced")
    first = await store.write_part(session.upload, 1, b"first")
    with monkeypatch.context() as patch:
        patch.setattr(source, "files_api", held)
        finishing = asyncio.create_task(store.complete_upload(session.upload, [first]))
        await asyncio.wait_for(resolving.wait(), 10)
    try:
        second = await store.write_part(session.upload, 1, b"replacement")
    finally:
        resume.set()
    with pytest.raises(StorageError, match="upload_conflict"):
        await finishing
    assert sent(fake, "complete-upload") == 0
    done = await store.complete_upload(session.upload, [second])
    assert done.info.size_bytes == len(b"replacement")
    await provider.aclose()
