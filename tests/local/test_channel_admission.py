"""Which channels a `/2` worker may emit to on Databricks: only those the stores schema holds."""

from __future__ import annotations

import pytest
from batten.hosting.databricks._channels import declared_settings, profile_of
from batten.hosting.databricks._stores_binding import StoresPlan
from batten.umf_postgres.local.prepared import PreparedCommand

CHANNEL = {
    "resource": "timesheets",
    "mode": "topic",
    "subscriptions": ["audit", "billing"],
    "profile": "json",
}
DECLARED = {
    "interface": "batten.messaging.channels/1",
    "resource": "timesheets",
    "mode": "topic",
    "subscriptions": ["audit", "billing"],
    "profiles": ["json"],
    "operations": ["publish", "stage", "receive", "ack"],
    "features": ["fanout"],
}
STORES = StoresPlan("batten_store", ("messaging",))


def command(**extra: object) -> PreparedCommand:
    return PreparedCommand("0" * 64, {"format": "umf.app.local-postgres/2", **extra})


def extras(declared: object) -> dict[str, dict[str, object]]:
    return {"messaging": {"settings": {"messaging": declared}}}


def test_the_profile_follows_the_command_format() -> None:
    assert profile_of(command()) == "umf.app.hosted-postgres/2"
    old = PreparedCommand("0" * 64, {"format": "umf.app.local-postgres/1"})
    assert profile_of(old) == "umf.app.hosted-postgres/1"


def test_declared_channels_pass_and_no_channels_need_nothing() -> None:
    both = declared_settings(
        extras([DECLARED]), command(channels={"t": CHANNEL}), STORES
    )
    assert both == {"messaging": [DECLARED]}
    assert declared_settings({}, command(), None) == {}


@pytest.mark.parametrize(
    "change",
    [
        {"resource": "elsewhere"},
        {"mode": "queue", "subscriptions": ["work"]},
        {"subscriptions": ["audit"]},
        {"profile": "avro"},
    ],
)
def test_a_channel_that_differs_from_the_declaration_is_refused(change: dict) -> None:
    with pytest.raises(ValueError, match="differs from the declared"):
        declared_settings(
            extras([DECLARED]), command(channels={"t": {**CHANNEL, **change}}), STORES
        )


def test_channels_need_the_stores_binding_to_list_messaging() -> None:
    wanted = command(channels={"t": CHANNEL})
    for stores in (None, StoresPlan("batten_store", ("permissions",))):
        with pytest.raises(ValueError, match="list messaging"):
            declared_settings(extras([DECLARED]), wanted, stores)


def test_a_declaration_without_publish_is_refused() -> None:
    receive_only = {**DECLARED, "operations": ["receive", "ack"]}
    with pytest.raises(ValueError, match="differs"):
        declared_settings(
            extras([receive_only]), command(channels={"t": CHANNEL}), STORES
        )


def test_a_declaration_without_stage_is_refused() -> None:
    """No `stage` operation means no `messaging/stage/<resource>` request, so every emitting
    action would be denied at run time; admission refuses it up front."""
    no_stage = {**DECLARED, "operations": ["publish", "receive", "ack"]}
    with pytest.raises(ValueError, match="differs"):
        declared_settings(extras([no_stage]), command(channels={"t": CHANNEL}), STORES)
