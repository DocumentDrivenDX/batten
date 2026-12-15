"""A Volumes write the host cannot record: not attempted, or of unknown effect."""

from __future__ import annotations

from collections.abc import Mapping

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
