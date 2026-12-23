"""An abort that meets a completion whose outcome is not yet known reports `unknown`."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping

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
from batten.storage import Limits, StorageError
from conftest import ASSUMED, ROOT, Clock, Grant


class SlowSource:
    """An app source whose credential resolution pauses, widening resolve's window."""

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
    """Delegates to the fake but pins its `warm` HEADs on a gate, holding transfer permits."""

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
    """Lets the fake publish a completion, then answers it with `status` and no ETag."""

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
    for _ in range(400):  # wait until the completion reaches the service
        if sent(fake, "complete-upload"):
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the completion never reached the service")
    receipt = await store.abort_upload(session.upload)
    assert receipt.outcome == "unknown"
    assert sent(fake, "abort-upload") == 0  # nothing native races the completion
    done = await finishing
    assert done.info.size_bytes == 1
    assert (await store.stat("meeting")).size_bytes == 1
    await provider.aclose()


async def test_an_abort_after_a_lost_completion_response_reports_unknown(
    limits: Limits,
) -> None:
    """A completion whose response was lost leaves the outcome unknown; abort keeps it so."""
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
    assert sent(fake, "abort-upload") == 0  # a 404 here would wrongly read as gone
    assert (await store.upload_status(session.upload)).state == "unknown"
    assert (await store.stat("lost")).size_bytes == 4  # the object did land
    await provider.aclose()


async def test_an_abort_retry_after_a_failed_abort_still_reaches_the_service(
    limits: Limits,
) -> None:
    """Only a lost completion blocks an abort; a failed one leaves the retry open."""
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("retry")
    fake.switches.rate_limit_after = len(fake.requests)  # the next request answers 429
    first = await store.abort_upload(session.upload)
    assert first.outcome == "unknown"
    assert (await store.upload_status(session.upload)).state == "unknown"
    fake.switches.rate_limit_after = None
    second = await store.abort_upload(session.upload)
    assert second.outcome == "aborted"
    assert sent(fake, "abort-upload") == 2  # the retry really went out
    assert not fake.uploads
    await provider.aclose()


async def test_a_completion_cancelled_before_the_request_leaves_the_session_open(
    limits: Limits,
) -> None:
    """A cancellation before dispatch restores `open`: nothing was sent, nothing is lost."""
    fake = FakeFilesApi()
    held = HeldApi(fake)
    provider = make(fake, limits, source=AppSource(held))
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("warm", b"warm")  # a target for the readers pinning permits
    session = await store.begin_upload("parked")
    part = await store.write_part(session.upload, 1, b"x")
    readers = [
        asyncio.create_task(store.stat("warm"))
        for _ in range(limits.max_active_transfers)
    ]
    for _ in range(400):  # every reader now pins one transfer permit
        if len(held.pinned) >= limits.max_active_transfers:
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("no reader reached the service")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):  # wait until the completion parks at the semaphore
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
        assert sent(fake, "complete-upload") == 0  # the request never went out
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
    """The check happens once after resolve, so a completion landing meanwhile wins."""
    fake = FakeFilesApi(switches=Switches(latency=0.1))
    provider = make(fake, limits, source=SlowSource(fake, 0.4))
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("landing")
    part = await store.write_part(session.upload, 1, b"x")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):  # wait until the completion reaches the service
        if sent(fake, "complete-upload"):
            break
        await asyncio.sleep(0.005)
    else:
        pytest.fail("the completion never reached the service")
    receipt = await store.abort_upload(session.upload)
    assert receipt.outcome == "already_complete"  # it landed while resolve paused
    assert sent(fake, "abort-upload") == 0
    done = await finishing
    assert done.info.size_bytes == 1
    assert (await store.stat("landing")).size_bytes == 1
    await provider.aclose()


@pytest.mark.parametrize("status", [500, 502, 503, 504, 200])
async def test_an_abort_after_an_indefinite_completion_answer_reports_unknown(
    limits: Limits, status: int
) -> None:
    """A 5xx, or a 2xx with no ETag, may follow a published object."""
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
    assert (await store.stat("answered")).size_bytes == 4  # the object did land
    await provider.aclose()


async def test_a_completion_cancelled_after_dispatch_is_unknown(limits: Limits) -> None:
    """Once the request left, a cancellation cannot say that nothing was published."""
    fake = FakeFilesApi(switches=Switches(latency=0.2))
    provider = make(fake, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("cancelled")
    part = await store.write_part(session.upload, 1, b"x")
    finishing = asyncio.create_task(store.complete_upload(session.upload, [part]))
    for _ in range(400):  # wait until the completion reaches the service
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
