"""Review findings on the hosted/local worker: deterministic limits, malformed JSON, dates, grants."""

from __future__ import annotations

from datetime import timedelta

import psycopg
import pytest
from batten.messaging import Limits
from batten.umf_postgres.local._effects import parse_reply
from test_multirow import EMIT, NOW, SUBMIT, Scripted, call, outbox, reply, rows

pytestmark = pytest.mark.integration
RECORDS = {"week": {"fields": ["id", "state"], "key": "id"}}


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": ["set"], "record": "week", "key": "w1", "values": {"state": "x"}},
        {"kind": "set", "record": ["week"], "key": "w1", "values": {"state": "x"}},
        {
            "kind": "set",
            "record": "week",
            "where": {"eq": [["state"], "x"]},
            "limit": 1,
        },
        {
            "kind": "set",
            "record": "week",
            "where": {"eq": ["state", "x"]},
            "limit": 1,
            "on_limit": ["step"],
        },
    ],
)
def test_wrong_typed_worker_members_are_a_value_error_not_a_host_fault(
    bad: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        parse_reply(reply([bad]), RECORDS, multi=True)


async def test_a_message_over_the_size_limit_is_a_recorded_rejection_not_retryable(
    database: str, staged: Scripted
) -> None:
    staged.message_limits = Limits(max_payload_bytes=64)
    big = {**EMIT, "payload": {"type": "week.submitted", "note": "x" * 500}}
    staged.raw = reply(SUBMIT, [big])
    first = await staged.invoke(call())
    assert (first.status, first.code) == ("precondition_failed", "MESSAGE_LIMIT")
    again = await staged.invoke(call())  # replayed from the receipt, not retried
    assert again.code == "MESSAGE_LIMIT"
    assert rows(database, "week") == [("w1", "open")]
    assert outbox(database) == ([], 0)


async def test_a_calendar_invalid_issued_at_is_invalid_not_unavailable(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT)
    refused = await staged.invoke(call(issued_at="2026-02-30T00:00:00Z"))
    assert (refused.status, refused.code) == ("invalid", "invalid")


async def test_the_guard_may_only_advance_the_publish_sequence(
    database: str, staged: Scripted
) -> None:
    with psycopg.connect(database, autocommit=True) as db:
        db.execute("SET ROLE batten_guard_runner")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("UPDATE batten_messaging.messaging_resources SET topology = 'x'")
        db.execute(
            "UPDATE batten_messaging.messaging_resources SET publish_seq = publish_seq"
        )


async def test_prune_runs_as_the_owner_when_the_runtime_login_cannot_delete(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT)
    assert (await staged.invoke(call("k-old"))).status == "succeeded"
    staged.clock = lambda: NOW + timedelta(days=30)
    assert await staged.prune(database) == 1
