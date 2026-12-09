"""Overlapping writes as the bundled host issues them (CONTRACT-015): up to
`BUNDLED_CONCURRENCY` calls at once, each on its own connection, against one database."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from batten.hosting.local._app_cli import BUNDLED_CONCURRENCY
from test_multirow import SUBMIT, call, reply, rows, worker

pytestmark = pytest.mark.integration


def slow() -> None:
    time.sleep(0.3)  # the action is open: later writers arrive while it holds the lock


async def test_a_retry_of_a_key_still_in_flight_waits_and_replays_its_receipt(
    database: str, tmp_path: Path
) -> None:
    one, two = (worker(tmp_path, database, multi=True) for _ in range(2))
    one.raw = two.raw = reply(SUBMIT[:1])
    one.after_evaluate = slow
    started = asyncio.ensure_future(one.invoke(call("k1")))
    await asyncio.sleep(0.1)
    retry = await two.invoke(call("k1"))
    first = await started
    assert (first.status, first.result["status"]) == ("succeeded", "applied")
    assert (retry.status, retry.result["status"]) == ("succeeded", "recovered")
    assert two.runs == 0  # the retry found the receipt and evaluated nothing
    assert rows(database, "week") == [("w1", "submitted")]


async def test_as_many_writers_as_the_host_serves_all_update_one_row_in_turn(
    database: str, tmp_path: Path
) -> None:
    """Every writer updates the same row while the earlier one still holds the lock. Were the
    lock taken after the snapshot, each later writer would update a row that changed under
    it and fail with 40001; with the lock first each starts from the committed state."""
    workers = [
        worker(tmp_path, database, multi=True) for _ in range(BUNDLED_CONCURRENCY)
    ]
    for number, app in enumerate(workers):
        app.raw = reply([
            {
                "record": "week",
                "kind": "update",
                "key": "w1",
                "values": {"state": f"s{number}"},
            }
        ])
        app.after_evaluate = slow
    outcomes = await asyncio.gather(
        *(app.invoke(call(f"k{n}")) for n, app in enumerate(workers))
    )
    assert [o.status for o in outcomes] == ["succeeded"] * BUNDLED_CONCURRENCY
    assert rows(database, "week")[0][1] in {f"s{n}" for n in range(BUNDLED_CONCURRENCY)}
