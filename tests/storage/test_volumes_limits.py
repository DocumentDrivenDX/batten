"""The host's object limit holds on the Volumes adapter before the service sees a byte."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
from batten.databricks.volumes import (
    AppSource,
    FilesBounds,
    VolumeJournal,
    create_provider,
)
from batten.databricks.volumes.fake import FakeFilesApi, Switches
from batten.storage import Any, Limits, PartReceipt, StorageError
from conftest import ASSUMED, ROOT, Clock, Grant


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
    assert len(parts) == 1  # the loser sent nothing natively
    done = await store.complete_upload(session.upload, written)
    assert done.info.size_bytes == 20
    await provider.aclose()


async def test_a_colon_in_a_key_is_refused_before_any_request(limits: Limits) -> None:
    """A colon is not portable, so Volumes refuses it as the other adapters do."""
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
