"""tx/2 lookup: the retained outcome of a keyed invocation, never a run."""

from __future__ import annotations

from dataclasses import replace

import pytest
from batten.contracts import Actor, OperationCall
from test_multirow import SUBMIT, Scripted, call, reply, rows

pytestmark = pytest.mark.integration


def lookup(key: str = "k1", issued_at: str | None = None) -> OperationCall:
    found = call(key)
    return replace(found, phase="observe", issued_at=issued_at or found.issued_at)


async def test_lookup_returns_the_retained_outcome_without_running(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT[:1])
    done = await staged.invoke(call())
    found = await staged.invoke(lookup())
    assert (found.status, found.result["status"]) == ("succeeded", "recovered")
    assert found.result["effects"] == done.result["effects"]
    assert staged.runs == 1
    assert rows(database, "week") == [("w1", "submitted")]


async def test_a_missing_receipt_is_not_found_and_executes_nothing(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT[:1])
    missing = await staged.invoke(lookup())
    assert (missing.status, missing.code) == ("not_found", "not_found")
    assert staged.runs == 0
    assert rows(database, "week") == [("w1", "open")]


async def test_a_different_issued_at_or_principal_does_not_disclose(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT[:1])
    await staged.invoke(call())
    other_time = await staged.invoke(lookup(issued_at="2026-01-01T00:00:00.5Z"))
    assert other_time.code in {"invocation_conflict", "receipt_expired", "invalid"}
    assert other_time.status == "invalid"
    stranger = replace(lookup(), actor=Actor("bob"))
    assert (await staged.invoke(stranger)).status == "denied"  # not a known actor


async def test_a_lookup_carries_no_inputs_or_cursor(staged: Scripted) -> None:
    staged.raw = reply(SUBMIT[:1])
    await staged.invoke(call())
    assert (await staged.invoke(replace(lookup(), inputs={"a": 1}))).code == "invalid"
    assert (await staged.invoke(replace(lookup(), cursor="x"))).code == "invalid"
