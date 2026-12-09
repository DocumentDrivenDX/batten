"""Review findings on the hosted/local worker: deterministic limits, malformed JSON, dates, grants."""

from __future__ import annotations

import json
from datetime import timedelta

import psycopg
import pytest
from batten.messaging import Limits
from test_multirow import (
    CHANNELS,
    EMIT,
    NOW,
    SUBMIT,
    Scripted,
    call,
    outbox,
    reply,
    rows,
)

pytestmark = pytest.mark.integration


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


async def test_prune_uses_the_login_it_is_given_not_the_workers_own(
    database: str, staged: Scripted
) -> None:
    staged.raw = reply(SUBMIT)
    assert (await staged.invoke(call("k-old"))).status == "succeeded"
    staged.clock = lambda: NOW + timedelta(days=30)
    staged._uri = (
        "host=invalid.invalid connect_timeout=1"  # the worker's own login would fail
    )
    assert await staged.prune(database) == 1


async def test_a_full_outbox_is_backpressure_before_the_commit_never_uncertain(
    database: str, staged: Scripted
) -> None:
    body = len(json.dumps(EMIT["payload"], sort_keys=True, separators=(",", ":")))
    subs = len(CHANNELS["timesheet-events"]["subscriptions"])
    staged.message_limits = Limits(max_pending_bytes=body * subs + 1)
    staged.raw = reply(SUBMIT, [EMIT, {**EMIT, "id": "second"}])
    full = await staged.invoke(call())
    assert (full.status, full.code) == ("unavailable", "backpressure")
    assert rows(database, "week") == [("w1", "open")]
    assert outbox(database) == ([], 0)


async def test_header_size_is_counted_in_bytes(database: str, staged: Scripted) -> None:
    staged.message_limits = Limits(max_header_bytes=10)
    staged.raw = reply(
        SUBMIT, [{**EMIT, "headers": {"k": "\U0001f600" * 4}}]
    )  # 17 bytes
    over = await staged.invoke(call())
    assert (over.status, over.code) == ("precondition_failed", "MESSAGE_LIMIT")


async def test_a_message_that_can_never_fit_is_a_rejection_not_a_retry(
    database: str, staged: Scripted
) -> None:
    staged.message_limits = Limits(max_pending_bytes=1)
    staged.raw = reply(SUBMIT, [EMIT])
    assert (await staged.invoke(call())).code == "MESSAGE_LIMIT"


@pytest.mark.parametrize("values", [{"state": {"x": 1}}, {"state": ["a"]}])
async def test_a_value_the_driver_cannot_send_is_the_workers_fault(
    database: str, staged: Scripted, values: dict[str, object]
) -> None:
    staged.raw = reply([
        {"kind": "set", "record": "week", "key": "w1", "values": values}
    ])
    refused = await staged.invoke(call())
    assert (refused.status, refused.code) == ("unavailable", "effects_rejected")


async def test_a_reply_nested_beyond_the_parser_is_the_workers_fault(
    database: str, staged: Scripted
) -> None:
    deep: object = "x"
    for _ in range(5000):
        deep = [deep]
    staged.raw = reply([
        {"kind": "set", "record": "week", "key": "w1", "values": {"state": deep}}
    ])
    assert (await staged.invoke(call())).code == "effects_rejected"


async def test_prune_refuses_with_a_value_error_when_the_database_does_(
    database: str, staged: Scripted
) -> None:
    with pytest.raises(ValueError, match="prune refused"):
        await staged.prune("host=invalid.invalid connect_timeout=1")
