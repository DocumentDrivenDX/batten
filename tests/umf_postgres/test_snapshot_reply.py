from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from batten.contracts import Actor, OperationCall
from batten.umf_postgres.local.app_engine import (
    AppAnswer,
    AppCall,
    AppEnginePostgres,
)
from test_multirow import SUBMIT, call, rows, worker

pytestmark = pytest.mark.integration


class Fixed:
    def __init__(self, effects: Sequence[dict[str, Any]]) -> None:
        self.effects = effects

    def answer(self, call: AppCall) -> AppAnswer:
        return AppAnswer({"ok": True, "week": "w1"}, self.effects)


def app(
    tmp_path: Path, database: str, effects: Sequence[dict[str, Any]]
) -> AppEnginePostgres:
    found = worker(tmp_path, database)
    plain = AppEnginePostgres(found.data, found.command, Fixed(effects))
    plain._uri, plain.clock = database, found.clock
    return plain


def snapshot() -> OperationCall:
    return OperationCall("snapshot", {}, Actor("ana"))


async def test_a_snapshot_without_effects_succeeds(
    database: str, tmp_path: Path
) -> None:
    outcome = await app(tmp_path, database, []).invoke(snapshot())
    assert outcome.status == "succeeded"


async def test_a_snapshot_that_writes_is_refused(database: str, tmp_path: Path) -> None:
    outcome = await app(tmp_path, database, SUBMIT[:1]).invoke(snapshot())
    assert outcome.status == "unavailable"
    assert rows(database, "week") == [("w1", "open")]


async def test_a_write_may_carry_no_effects(database: str, tmp_path: Path) -> None:
    assert (await app(tmp_path, database, []).invoke(call("a"))).status == "succeeded"
