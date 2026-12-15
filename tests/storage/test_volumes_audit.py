"""A Volumes write the host cannot record: not attempted, or of unknown effect."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace

import pytest
from batten.databricks.volumes.fake import FakeFilesApi
from batten.storage import Any, Limits, StorageError
from test_volumes import Person, make, puts


class Losing(Person):
    """Cannot record one kind of outcome."""

    def __init__(self, lose: str) -> None:
        super().__init__()
        self.lose = lose

    async def observe(
        self,
        operation: str,
        code: str,
        effect: str,
        incident_id: str,
        metrics: Mapping[str, int | float | None],
    ) -> None:
        if code == self.lose:
            raise RuntimeError("fabricated sink failure")
        await super().observe(operation, code, effect, incident_id, metrics)


@pytest.mark.parametrize(
    ("lose", "effect", "stored"), [("started", "none", 0), ("complete", "unknown", 1)]
)
async def test_a_write_that_cannot_be_recorded(
    limits: Limits, lose: str, effect: str, stored: int
) -> None:
    fake = FakeFilesApi()
    provider = make(fake, limits)
    await provider.prepare()
    before = puts(fake)
    with pytest.raises(StorageError) as refused:
        await provider.bind(Losing(lose)).write("k", b"x", condition=Any())
    assert (refused.value.code, refused.value.effect) == ("unavailable", effect)
    assert puts(fake) - before == stored
    await provider.aclose()


class Hanging(Person):
    """Never finishes recording a success; notes the effect of every other frame."""

    def __init__(self) -> None:
        super().__init__()
        self.reached, self.effects = asyncio.Event(), dict[str, str]()

    async def observe(
        self,
        operation: str,
        code: str,
        effect: str,
        incident_id: str,
        metrics: Mapping[str, int | float | None],
    ) -> None:
        if code == "complete":
            self.reached.set()
            await asyncio.Event().wait()
        self.effects[code] = effect


# Long enough for everything before the stall on a loaded runner. The record never finishes,
# so the outcome does not depend on how long that work takes.
STALLED_DEADLINE_MS = 2000


async def test_a_write_whose_record_times_out_is_of_unknown_effect(
    limits: Limits,
) -> None:
    fake, person = FakeFilesApi(), Hanging()
    provider = make(fake, replace(limits, operation_timeout_ms=STALLED_DEADLINE_MS))
    await provider.prepare()
    before = puts(fake)
    with pytest.raises(StorageError) as refused:
        await provider.bind(person).write("k", b"x", condition=Any())
    assert person.reached.is_set()  # so the refusal is the stall's
    assert puts(fake) - before == 1
    assert (refused.value.code, refused.value.effect) == ("timeout", "unknown")
    assert person.effects["timeout"] == "unknown"
    person.reached.clear()
    with pytest.raises(StorageError) as refused:
        await provider.bind(person).stat("k")
    assert person.reached.is_set()
    assert (refused.value.code, refused.value.effect) == ("timeout", "none")
    await provider.aclose()


async def test_a_write_cancelled_while_it_is_recorded_is_of_unknown_effect(
    limits: Limits,
) -> None:
    fake, person = FakeFilesApi(), Hanging()
    provider = make(fake, limits)
    await provider.prepare()
    writing = asyncio.create_task(
        provider.bind(person).write("k", b"x", condition=Any())
    )
    await person.reached.wait()
    writing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await writing
    assert person.effects["cancelled"] == "unknown"
    await provider.aclose()
