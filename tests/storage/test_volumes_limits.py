"""The host's object limit holds on the Volumes adapter before the service sees a byte."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
from batten.databricks.volumes import (
    AppSource,
    FilesBounds,
    VolumeJournal,
    create_provider,
)
from batten.databricks.volumes.fake import FakeFilesApi
from batten.storage import Any, Limits, StorageError
from conftest import ROOT, Clock, Grant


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
