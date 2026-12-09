"""The use-time `messaging/stage/<resource>` check before an action stages messages."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from test_multirow import EMIT, SUBMIT, Scripted, call, outbox, reply, rows

pytestmark = pytest.mark.integration


def answering(status: str, asked: list[str]) -> Callable[[str], Awaitable[str]]:
    async def gate(resource: str) -> str:
        asked.append(resource)
        return status

    return gate


async def test_an_approved_stage_grant_lets_the_action_commit(
    database: str, staged: Scripted
) -> None:
    asked: list[str] = []
    staged.stage_gate = answering("approved", asked)
    staged.raw = reply(SUBMIT, [EMIT, {**EMIT, "id": "again"}])
    assert (await staged.invoke(call())).status == "succeeded"
    assert len(asked) == 1  # once per distinct resource
    assert len(outbox(database)[0]) == 2


@pytest.mark.parametrize(
    ("status", "outcome", "code"),
    [
        ("denied", "denied", "permission_denied"),
        ("absent", "denied", "permission_denied"),
        ("revoked", "denied", "permission_revoked"),
        ("expired", "denied", "permission_expired"),
        ("unavailable", "unavailable", "ledger_unavailable"),
    ],
)
async def test_a_refused_grant_applies_nothing_and_records_no_receipt(
    database: str, staged: Scripted, status: str, outcome: str, code: str
) -> None:
    staged.stage_gate = answering(status, [])
    staged.raw = reply(SUBMIT, [EMIT])
    refused = await staged.invoke(call())
    assert (refused.status, refused.code) == (outcome, code)
    assert rows(database, "week") == [("w1", "open")]
    assert outbox(database) == ([], 0)
    staged.stage_gate = None  # once granted, the same key runs: no receipt was kept
    assert (await staged.invoke(call())).status == "succeeded"


async def test_a_gate_that_raises_fails_closed(database: str, staged: Scripted) -> None:
    async def broken(resource: str) -> str:
        raise RuntimeError(resource)

    staged.stage_gate = broken
    staged.raw = reply(SUBMIT, [EMIT])
    assert (await staged.invoke(call())).code == "ledger_unavailable"


async def test_an_action_without_messages_never_asks(
    database: str, staged: Scripted
) -> None:
    asked: list[str] = []
    staged.stage_gate = answering("denied", asked)
    staged.raw = reply(SUBMIT)
    assert (await staged.invoke(call())).status == "succeeded"
    assert asked == []
