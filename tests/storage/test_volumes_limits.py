from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace

import pytest
from batten.databricks.volumes import (
    AppSource,
    FilesBounds,
    VolumeJournal,
    create_provider,
)
from batten.databricks.volumes.fake import FakeFilesApi, FakeResponse, Switches
from batten.storage import Any, Limits, PartReceipt, StorageError
from conftest import ASSUMED, ROOT, Clock, Grant


class TimedApi(FakeFilesApi):
    """Answers a method or upload action no earlier than its set time."""

    def __init__(self) -> None:
        super().__init__()
        self.answer_at: dict[str, float] = {}
        self.calls: list[tuple[str, float, float]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float,
    ) -> FakeResponse:
        name = (query or {}).get("action", method)
        self.calls.append((name, time.monotonic(), timeout))
        due = self.answer_at.get(name, 0.0)
        time.sleep(max(0.0, due - time.monotonic()))
        return super().request(
            method, path, query=query, headers=headers, body=body, timeout=timeout
        )


@pytest.mark.parametrize("chunked", [False, True])
async def test_an_object_over_its_limit_is_refused_before_anything_is_sent(
    limits: Limits, chunked: bool
) -> None:
    mib = 1 << 20
    limits = replace(limits, max_object_bytes=mib, max_part_bytes=5 * mib)
    fake = FakeFilesApi(FilesBounds(min_part_bytes=5 * mib))
    provider = create_provider(
        AppSource(fake), ROOT, limits, clock=Clock(), journal=VolumeJournal(ROOT)
    )
    await provider.prepare()
    store = provider.bind(Grant())

    async def pieces() -> AsyncIterator[bytes]:
        for _ in range(32):
            yield bytes(mib // 16)

    with pytest.raises(StorageError) as refused:
        body = pieces() if chunked else bytes(2 * mib)
        await store.write("big", body, condition=Any())
    assert (refused.value.code, refused.value.effect) == ("limit_exceeded", "none")
    assert fake.requests == []
    await store.write("full", bytes(mib), condition=Any())
    assert (await store.stat("full")).size_bytes == mib
    await provider.aclose()


async def test_two_concurrent_writes_of_one_part_number_refuse_with_a_conflict(
    limits: Limits,
) -> None:
    """CONTRACT-006: parallel writes of the same part number refuse with `upload_conflict`."""
    fake = FakeFilesApi(switches=Switches(latency=0.05))
    provider = create_provider(
        AppSource(fake),
        ROOT,
        limits,
        clock=Clock(),
        journal=VolumeJournal(ROOT),
        assume_features=ASSUMED,
    )
    await provider.prepare()
    store = provider.bind(Grant())
    session = await store.begin_upload("contended")

    written: list[PartReceipt] = []

    async def attempt(body: bytes) -> str:
        try:
            receipt = await store.write_part(session.upload, 1, body)
            assert receipt.part_number == 1
            written.append(receipt)
            return "written"
        except StorageError as error:
            return error.code

    results = await asyncio.gather(attempt(b"x" * 20), attempt(b"y" * 20))
    assert sorted(results) == ["upload_conflict", "written"]
    parts = [
        r
        for r in fake.requests
        if r.method == "PUT" and r.query.get("part_number") == "1"
    ]
    assert len(parts) == 1
    done = await store.complete_upload(session.upload, written)
    assert done.info.size_bytes == 20
    await provider.aclose()


async def test_a_colon_in_a_key_is_refused_before_any_request(limits: Limits) -> None:
    fake = FakeFilesApi()
    provider = create_provider(
        AppSource(fake),
        ROOT,
        limits,
        clock=Clock(),
        journal=VolumeJournal(ROOT),
        assume_features=ASSUMED,
    )
    await provider.prepare()
    store = provider.bind(Grant())
    for bad in ("notes:2026", "dir/notes:2026", ":lead"):
        with pytest.raises(StorageError) as refused:
            await store.write(bad, b"x", condition=Any())
        assert refused.value.code == "invalid_key"
    with pytest.raises(StorageError) as stat:
        await store.stat("notes:2026")
    assert stat.value.code == "invalid_key"
    with pytest.raises(StorageError) as listed:
        await store.list(prefix="notes:", limit=1)
    assert listed.value.code == "invalid_key"
    assert not fake.requests
    await provider.aclose()


async def test_a_refused_write_keeps_its_error_when_cleanup_passes_the_timeout(
    limits: Limits,
) -> None:
    fake = TimedApi()
    limits = replace(limits, operation_timeout_ms=1000)
    provider = create_provider(
        AppSource(fake),
        ROOT,
        limits,
        clock=Clock(),
        journal=VolumeJournal(ROOT),
        assume_features=ASSUMED,
    )
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("taken", b"first")
    started = time.monotonic()
    fake.answer_at = {"complete-upload": started + 0.5, "abort-upload": started + 1.2}
    with pytest.raises(StorageError) as refused:
        await store.write("taken", bytes(limits.max_part_bytes + 1))
    assert (refused.value.code, refused.value.effect) == ("precondition_failed", "none")
    assert not fake.uploads
    assert not any(".batten-uploads" in path for path in fake.files)
    await provider.aclose()


async def test_cleanup_waiting_for_a_slot_keeps_its_time_limit(limits: Limits) -> None:
    fake = TimedApi()
    limits = replace(limits, operation_timeout_ms=2000, max_active_transfers=1)
    provider = create_provider(
        AppSource(fake),
        ROOT,
        limits,
        clock=Clock(),
        journal=VolumeJournal(ROOT),
        assume_features=ASSUMED,
    )
    await provider.prepare()
    store = provider.bind(Grant())
    await store.write("taken", b"first")
    fake.calls.clear()
    started = time.monotonic()
    fake.answer_at = {"complete-upload": started + 0.5, "HEAD": started + 1.1}
    writing = asyncio.create_task(
        store.write("taken", bytes(limits.max_part_bytes + 1))
    )
    while not any(name == "complete-upload" for name, _, _ in fake.calls):
        assert not writing.done()
        await asyncio.sleep(0.005)
    reading = asyncio.create_task(store.stat("taken"))
    with pytest.raises(StorageError, match="precondition_failed"):
        await writing
    await reading
    calls = {name: (at, timeout) for name, at, timeout in fake.calls}
    (read_at, _), (abort_at, timeout) = calls["HEAD"], calls["abort-upload"]
    assert read_at < abort_at
    assert abort_at + timeout < read_at + limits.operation_timeout_ms / 1000 + 0.2
    assert not fake.uploads
    await provider.aclose()
