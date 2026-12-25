"""US-006-AC5/6: listing continuation and upload lifecycle whole outcomes."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import threading
from multiprocessing.connection import Connection
from pathlib import Path

import pytest
from batten.storage import (
    Any,
    Limits,
    Matches,
    PartReceipt,
    StorageError,
    UploadRef,
)
from batten.storage.local import LocalProvider, create_store, initialize
from batten.storage.local._filesystem import JSONMap
from batten.storage.local._upload_state import UploadState
from conftest import Grant


async def test_listing_projection_progress_and_scoped_cursors(
    local: tuple[LocalProvider, Grant],
) -> None:
    provider, grant = local
    store = provider.bind(grant)
    for key in ["a", "b", "c", "folder/c", "folder/deep/d"]:
        await store.write(key, b"fabricated")
    cursor = None
    keys: list[str] = []
    prefixes: list[str] = []
    while True:
        page = await store.list(limit=2, cursor=cursor)
        keys.extend(item.key for item in page.items)
        prefixes.extend(page.common_prefixes)
        assert len(page.items) + len(page.common_prefixes) <= 2
        cursor = page.next_cursor
        if cursor is None:
            break
    assert sorted(keys) == ["a", "b", "c"] and prefixes == ["folder/"]
    page = await store.list(prefix="folder/", recursive=True, detail="basic", limit=2)
    assert sorted(item.key for item in page.items) == ["folder/c", "folder/deep/d"]
    assert all(getattr(item, "size_bytes", None) is None for item in page.items)
    assert page.common_prefixes == ()

    grant.hidden.add("b")
    page = await store.list(limit=1)
    assert page.next_cursor is not None
    with pytest.raises(StorageError, match="cursor_invalid"):
        await store.list(limit=2, cursor=page.next_cursor)
    stranger = Grant()
    stranger.identity = "other-fabricated-actor"
    with pytest.raises(StorageError, match="cursor_invalid"):
        await provider.bind(stranger).list(limit=1, cursor=page.next_cursor)
    found = [item.key for item in page.items]
    while page.next_cursor is not None:
        page = await store.list(limit=1, cursor=page.next_cursor)
        found.extend(item.key for item in page.items)
    assert sorted(found) == ["a", "c"]


async def test_upload_manifest_completion_and_reattachment(
    local: tuple[LocalProvider, Grant],
) -> None:
    provider, grant = local
    store = provider.bind(grant)
    upload = await store.begin_upload("assembled")
    second = await store.write_part(upload.upload, 2, b"world")
    first = await store.write_part(upload.upload, 1, b"hello ")
    with pytest.raises(StorageError, match="upload_conflict"):
        await store.complete_upload(upload.upload, [second, first])
    parts = await store.list_parts(upload.upload, limit=2)
    assert [item.part_number for item in parts.items] == [1, 2]
    done = await store.complete_upload(upload.upload, [first, second])
    assert (await store.complete_upload(upload.upload, [first, second])) == done
    assert (await store.abort_upload(upload.upload)).outcome == "already_complete"
    async with store.open_read("assembled") as stream:
        assert b"".join([part async for part in stream]) == b"hello world"
    conflicting = await store.begin_upload(
        "assembled", condition=Matches(done.info.version)
    )
    part = await store.write_part(conflicting.upload, 1, b"stale")
    await store.write("assembled", b"new", condition=Any())
    with pytest.raises(StorageError, match="precondition_failed"):
        await store.complete_upload(conflicting.upload, [part])
    assert (await store.abort_upload(conflicting.upload)).outcome == "aborted"
    session = await store.begin_upload("resume")
    old = await store.write_part(session.upload, 1, b"old")
    current = await store.write_part(session.upload, 1, b"current")
    with pytest.raises(StorageError, match="upload_conflict"):
        await store.complete_upload(session.upload, [old])
    await store.aclose()
    await provider.aclose()
    restarted = create_store(provider.root, provider.limits)
    await restarted.prepare()
    rebound = restarted.bind(grant)
    assert (await rebound.upload_status(session.upload)).state == "open"
    receipt = await rebound.complete_upload(session.upload, [current])
    assert receipt.info.size_bytes == 7
    await restarted.aclose()


def crash_during_publish(root: Path, limits: Limits, connection: Connection) -> None:
    real_save = UploadState.save

    def save(self: UploadState, upload: UploadRef, value: JSONMap) -> None:
        if value["state"] == "complete":
            os._exit(0)
        real_save(self, upload, value)

    async def run() -> None:
        provider = create_store(root, limits)
        await provider.prepare()
        store = provider.bind(Grant())
        upload = await store.begin_upload("crashed-completion")
        receipt = await store.write_part(upload.upload, 1, b"fabricated")
        connection.send((
            upload.upload.id,
            receipt.part_number,
            receipt.size_bytes,
            receipt.token,
        ))
        UploadState.save = save
        await store.complete_upload(upload.upload, [receipt])

    asyncio.run(run())


async def test_a_crashed_completer_settles_to_unknown(
    tmp_path: Path, limits: Limits
) -> None:
    root = tmp_path / "objects"
    await initialize(root)
    context = multiprocessing.get_context("fork")
    parent, child = context.Pipe()
    process = context.Process(target=crash_during_publish, args=(root, limits, child))
    process.start()
    child.close()
    assert parent.poll(30), "the crashing completer never staged its part"
    upload_id, number, size, token = parent.recv()
    parent.close()
    process.join(30)
    assert not process.is_alive()
    assert process.exitcode == 0

    provider = create_store(root, limits)
    await provider.prepare()
    store = provider.bind(Grant())
    upload = UploadRef(upload_id)
    receipt = PartReceipt(upload, number, size, token, None)
    assert (await store.stat("crashed-completion")).size_bytes == size
    assert (await store.upload_status(upload)).state == "unknown"
    assert (await store.upload_status(upload)).state == "unknown"
    with pytest.raises(StorageError, match="upload_conflict"):
        await store.complete_upload(upload, [receipt])
    assert (await store.abort_upload(upload)).outcome == "unknown"
    await provider.aclose()


async def test_status_leaves_a_just_claimed_completion_alone(
    local: tuple[LocalProvider, Grant], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, grant = local
    store = provider.bind(grant)
    upload = await store.begin_upload("claimed")
    part = await store.write_part(upload.upload, 1, b"fabricated")
    claim = provider.uploads._claim_completion
    seen: list[str] = []

    def observed(
        ref: UploadRef, identity: str, parts: list[PartReceipt]
    ) -> tuple[JSONMap, int | None]:
        claimed = claim(ref, identity, parts)
        seen.append(asyncio.run(store.upload_status(ref)).state)
        return claimed

    monkeypatch.setattr(provider.uploads, "_claim_completion", observed)
    await store.complete_upload(upload.upload, [part])
    assert seen == ["completing"]
    assert (await store.upload_status(upload.upload)).state == "complete"


async def test_a_stale_status_read_keeps_a_successful_completion(
    local: tuple[LocalProvider, Grant], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, grant = local
    store = provider.bind(grant)
    upload = await store.begin_upload("finishing")
    part = await store.write_part(upload.upload, 1, b"fabricated")
    published, resume, finished = (threading.Event() for _ in range(3))
    real_save, real_lock = UploadState.save, provider.fs.session_lock

    def save(self: UploadState, ref: UploadRef, value: JSONMap) -> None:
        if value["state"] == "complete":
            published.set()
            assert resume.wait(10)
        real_save(self, ref, value)

    monkeypatch.setattr(UploadState, "save", save)
    completion = asyncio.create_task(store.complete_upload(upload.upload, [part]))
    completion.add_done_callback(lambda _: finished.set())
    assert await asyncio.to_thread(published.wait, 10)

    def lock_after_completion(ref: str) -> int | None:
        resume.set()
        assert finished.wait(10)
        return real_lock(ref)

    monkeypatch.setattr(provider.fs, "session_lock", lock_after_completion)
    assert (await store.upload_status(upload.upload)).state == "complete"
    await completion
    assert (await store.upload_status(upload.upload)).state == "complete"


async def test_a_completion_cancelled_while_saving_keeps_its_receipt(
    local: tuple[LocalProvider, Grant], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, grant = local
    store = provider.bind(grant)
    upload = await store.begin_upload("saved")
    part = await store.write_part(upload.upload, 1, b"fabricated")
    saving, resume = threading.Event(), threading.Event()
    real_save = UploadState.save

    def save(self: UploadState, ref: UploadRef, value: JSONMap) -> None:
        if value["state"] == "complete":
            saving.set()
            assert resume.wait(10)
        real_save(self, ref, value)

    monkeypatch.setattr(UploadState, "save", save)
    completion = asyncio.create_task(store.complete_upload(upload.upload, [part]))
    try:
        assert await asyncio.to_thread(saving.wait, 10)
        completion.cancel()
        await asyncio.sleep(0)
    finally:
        resume.set()
    with pytest.raises(asyncio.CancelledError):
        await completion
    status = await store.upload_status(upload.upload)
    assert status.state == "complete"
    assert status.receipt is not None
    assert await store.complete_upload(upload.upload, [part]) == status.receipt
    assert (await store.abort_upload(upload.upload)).outcome == "already_complete"


async def test_a_completion_cancelled_while_claiming_stays_open(
    local: tuple[LocalProvider, Grant], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, grant = local
    store = provider.bind(grant)
    upload = await store.begin_upload("cancelled")
    part = await store.write_part(upload.upload, 1, b"fabricated")
    claim = provider.uploads._claim_completion
    claimed, resume = threading.Event(), threading.Event()

    def held(
        ref: UploadRef, identity: str, parts: list[PartReceipt]
    ) -> tuple[JSONMap, int | None]:
        result = claim(ref, identity, parts)
        claimed.set()
        assert resume.wait(10)
        return result

    monkeypatch.setattr(provider.uploads, "_claim_completion", held)
    completion = asyncio.create_task(store.complete_upload(upload.upload, [part]))
    assert await asyncio.to_thread(claimed.wait, 10)
    completion.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await completion
    monkeypatch.undo()
    assert (await store.upload_status(upload.upload)).state == "open"
    await store.complete_upload(upload.upload, [part])
