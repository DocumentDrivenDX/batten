"""Set-selecting effects run in the action transaction, on native PostgreSQL (integration tier)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import psycopg
import pytest
from test_multirow import (
    EMIT,
    SUBMIT,
    Scripted,
    call,
    outbox,
    reply,
    rows,
    worker,
)

pytestmark = pytest.mark.integration
WEEK = {"eq": ["week", "w1"]}
SUBMIT_WEEK = SUBMIT[0]  # exact-key update of week w1 to submitted


def lock(**extra: Any) -> dict[str, Any]:
    return {
        "id": "lock",
        "record": "entry",
        "kind": "set",
        "where": WEEK,
        "limit": 8,
        "values": {"locked": True},
        **extra,
    }


def check(**expect: int) -> dict[str, Any]:
    return {
        "id": "check",
        "record": "entry",
        "kind": "assert",
        "where": {"and": [WEEK, {"eq": ["locked", True]}]},
        "limit": 8,
        "expect": expect,
    }


async def test_an_assert_after_a_set_sees_its_writes_and_a_met_expectation_commits(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply([SUBMIT_WEEK, lock(), check(min=2, max=2)], [EMIT])
    done = await staged.invoke(call())
    assert done.status == "succeeded"
    assert rows(database, "week") == [("w1", "submitted")]
    assert [r[2] for r in rows(database, "entry")] == [True, True]
    assert len(outbox(database)[0]) == 1


async def test_an_unmet_expectation_rolls_everything_back_and_replays(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply([SUBMIT_WEEK, lock(), check(min=3, max=3)], [EMIT])
    refused = await staged.invoke(call())
    assert (refused.status, refused.code) == ("precondition_failed", "expect_unmet")
    assert (refused.result["effect"], refused.result["index"]) == ("check", 2)
    assert rows(database, "week") == [("w1", "open")]
    assert [r[2] for r in rows(database, "entry")] == [False, False]
    assert outbox(database) == ([], 0)
    again = await staged.invoke(call())
    assert (again.code, again.result["status"], staged.runs) == (
        "expect_unmet",
        "recovered",
        1,
    )


async def test_overflow_is_limit_exceeded_before_expect_is_compared(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply([lock(limit=1, expect={"min": 5})])
    refused = await staged.invoke(call())
    assert (refused.code, refused.result["effect"]) == ("limit_exceeded", "lock")
    assert [r[2] for r in rows(database, "entry")] == [False, False]


async def test_a_set_that_selects_exactly_the_limit_applies(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply([lock(limit=2, expect={"min": 2, "max": 2})])
    assert (await staged.invoke(call())).status == "succeeded"
    assert [r[2] for r in rows(database, "entry")] == [True, True]


async def test_delete_by_where_and_effects_see_earlier_effects(
    database: str, staged: Scripted
) -> None:
    gone = {
        "record": "entry",
        "kind": "delete",
        "where": {"in": ["id", ["e1", "e3"]]},
        "limit": 2,
    }
    add = {"record": "entry", "kind": "insert", "values": {"id": "e3", "week": "w1"}}
    staged.raw = reply([add, gone, lock(expect={"min": 1, "max": 1})])
    assert (await staged.invoke(call())).status == "succeeded"
    assert rows(database, "entry") == [("e2", "w1", True)]  # e1 and the new e3 are gone


async def test_a_row_committed_by_another_session_mid_action_is_not_seen(
    database: str, tmp_path: Path
) -> None:
    """One snapshot for the whole action: the assert counts the two rows that existed when it
    started, and the action serializes before the other session's insert."""
    app = worker(tmp_path, database, multi=True)
    exactly_two = {**check(min=2, max=2), "where": WEEK}
    app.raw = reply([exactly_two])

    def concurrent_insert() -> None:
        with psycopg.connect(database, autocommit=True) as other:
            other.execute("INSERT INTO app_data.entry VALUES ('e9', 'w1', true)")

    app.after_evaluate = concurrent_insert
    assert (await app.invoke(call())).status == "succeeded"
    assert len(rows(database, "entry")) == 3
