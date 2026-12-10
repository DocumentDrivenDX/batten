"""Staging messages in an action is a grant of its own, apart from publishing."""

from __future__ import annotations

from batten.capabilities import permission_drafts

MESSAGING = {
    "interface": "batten.messaging.channels/1",
    "resource": "timesheet",
    "mode": "queue",
    "operations": ["publish", "stage", "receive", "ack"],
    "subscriptions": ["work"],
    "profiles": ["review-json-v1"],
    "features": ["transactional_publish"],
}


def keys(operations: list[str]) -> set[str]:
    settings = {"messaging": [{**MESSAGING, "operations": operations}]}
    return {d.key for d in permission_drafts(settings)}


def test_a_requirement_that_stages_asks_for_a_stage_grant() -> None:
    assert keys(["publish", "stage", "receive", "ack"]) == {
        "messaging/resource/timesheet",
        "messaging/stage/timesheet",
    }


def test_one_that_does_not_stage_asks_only_for_the_resource() -> None:
    assert keys(["publish", "receive", "ack"]) == {"messaging/resource/timesheet"}
