from datetime import UTC, datetime

import pytest
from batten.permissions import (
    Approver,
    Draft,
    Ledger,
    MemoryStore,
    PermissionsError,
    Policy,
    holds,
)

OWNER = Approver("dana", frozenset({"owner:governed/table/orders"}))


async def test_an_owner_role_stops_at_its_own_key_boundary():
    ledger = Ledger(MemoryStore(), Policy(), lambda: datetime(2026, 1, 1, tzinfo=UTC))
    (table, child, sibling) = await ledger.submit(
        "review-queue",
        "r1",
        "a" * 64,
        [
            Draft("governed/table/orders", {"columns": ["id"]}, True, "data"),
            Draft("governed/table/orders/x", {}, False, "data"),
            Draft("governed/table/orders_archive", {}, False, "data"),
        ],
        requested_by="mallory",
    )
    assert (
        await ledger.decide(
            table.id, "approve", OWNER, decision_id="t", expected_version=1
        )
        == "approved"
    )
    assert (
        await ledger.decide(
            child.id, "approve", OWNER, decision_id="c", expected_version=1
        )
        == "approved"
    )
    rule = Policy().rule("data")
    assert holds(OWNER, sibling, rule) is None
    with pytest.raises(PermissionsError) as refused:
        await ledger.decide(
            sibling.id, "approve", OWNER, decision_id="s", expected_version=1
        )
    assert refused.value.code == "approval_insufficient"
    assert await ledger.pending(OWNER) == ()
