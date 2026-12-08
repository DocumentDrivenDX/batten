"""Stepped selector effects (umf.actions.sets/1 optional stepping), native PostgreSQL."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import psycopg
import pytest
from test_multirow import Scripted, call, reply, rows
from test_sets import lock

pytestmark = pytest.mark.integration


@pytest.fixture
def three(database: str) -> str:
    with psycopg.connect(database, autocommit=True) as db:
        db.execute("INSERT INTO app_data.entry VALUES ('e3', 'w1', false)")
    return database


def stepping(**extra: Any) -> dict[str, Any]:
    return lock(limit=2, on_limit="step", **extra)


async def test_a_stepped_set_applies_a_page_and_reports_where_to_resume(
    three: str, staged: Scripted
) -> None:
    staged.raw = reply([stepping()])
    first = await staged.invoke(call())
    assert first.status == "succeeded"
    assert first.result["step"] == {"matched": 2, "more": True, "last": "e2"}
    assert [r[2] for r in rows(three, "entry")] == [True, True, False]
    again = await staged.invoke(call())
    assert again.result["step"] == first.result["step"]  # replay, not a rerun
    assert staged.runs == 1


async def test_a_continuation_resumes_strictly_after_the_cursor(
    three: str, staged: Scripted
) -> None:
    staged.raw = reply([stepping()])
    done = await staged.invoke(replace(call("k2"), cursor="e1"))
    assert done.result["step"] == {"matched": 2, "more": False, "last": "e3"}
    assert [r[2] for r in rows(three, "entry")] == [False, True, True]


async def test_a_cursor_with_nothing_to_step_is_invalid(staged: Scripted) -> None:
    staged.raw = reply([lock()])
    refused = await staged.invoke(replace(call(), cursor="e1"))
    assert refused.status == "invalid"


async def test_the_same_key_with_another_cursor_is_a_conflict(
    three: str, staged: Scripted
) -> None:
    staged.raw = reply([stepping()])
    await staged.invoke(call())
    other = await staged.invoke(replace(call(), cursor="e1"))
    assert (other.status, other.code) == ("invalid", "invocation_conflict")


async def test_the_overflow_identity_counts_toward_expect(
    three: str, staged: Scripted
) -> None:
    staged.raw = reply([stepping(expect={"min": 2, "max": 2})])
    refused = await staged.invoke(call())
    assert (refused.status, refused.code) == ("precondition_failed", "expect_unmet")
    assert [r[2] for r in rows(three, "entry")] == [False, False, False]
