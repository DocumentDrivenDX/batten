"""An abort that meets a completion whose outcome is not yet known reports `unknown`."""

from __future__ import annotations

import asyncio

import pytest
from batten.databricks.volumes import (
    AppSource,
    VolumeJournal,
    VolumesProvider,
    create_provider,
)
from batten.databricks.volumes.fake import FakeFilesApi, Switches
from batten.storage import Limits, StorageError
from conftest import ASSUMED, ROOT, Clock, Grant


def make(fake: FakeFilesApi, limits: Limits) -> VolumesProvider:
    return create_provider(
        AppSource(fake),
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