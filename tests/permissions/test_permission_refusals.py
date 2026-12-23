"""What `Ledger.decide` must refuse: approvals under a deny envelope and conditions no
use-time reader enforces."""

import pytest
from batten.permissions import Approver, Draft, Ledger, MemoryStore, PermissionsError
from batten.permissions import _ledger as ledger_mod

SHA = "a" * 64
OPS = Approver("ops", frozenset({"operator"}))
OPS2 = Approver("ops2", frozenset({"operator", "secret-owner"}))
HOST = Draft(
    "egress/host/api.example.com",
    {"methods": ["GET", "POST"], "timeout_ms": 5000},
    True,
    "external",
)
SECRET = Draft(
    "secrets/send/crm-api@api.example.com",
    {"purpose": "crm-api", "timeout_ms": 5000},
    True,
    "credential",
)


async def pending():
    ledger = Ledger(MemoryStore())
    (host,) = await ledger.submit(
        "review-queue", "r1", SHA, [HOST], requested_by="author"
    )
    return ledger, host


async def test_deny_envelope_blocks_approval_of_an_already_pending_request():
    ledger, host = await pending()
    await ledger.add_envelope("ban", "egress/host/api.example.com", "deny", OPS)
    with pytest.raises(PermissionsError) as denied:
        await ledger.decide(
            host.id, "approve", OPS, decision_id="d0", expected_version=1
        )
    assert denied.value.code == "permission_denied"
    assert (await ledger.key_status("review-queue", "r1", host.key)) == "pending"
    assert not ledger._state.grants
    # a denial still records
    status = await ledger.decide(
        host.id, "deny", OPS, decision_id="d1", expected_version=1
    )
    assert status == "denied" and not ledger._state.grants


async def test_conditions_on_fields_no_reader_enforces_are_refused():
    ledger, host = await pending()
    with pytest.raises(PermissionsError) as refused:
        await ledger.decide(
            host.id,
            "approve",
            OPS,
            decision_id="d0",
            expected_version=1,
            conditions={"timeout_ms": 1000},
        )
    assert refused.value.code == "invalid_request"
    # the enforced field is still accepted, and the declared value stands
    status = await ledger.decide(
        host.id,
        "approve",
        OPS,
        decision_id="d1",
        expected_version=1,
        conditions={"methods": ["GET"]},
    )
    params = next(iter(ledger._state.grants.values())).params
    assert status == "approved"
    assert params == {"methods": ["GET"], "timeout_ms": 5000}


async def test_grant_refuses_a_partial_approval_with_an_unenforced_condition(
    monkeypatch,
):
    # A first approval recorded before the enforcement list existed carries a
    # condition no reader enforces; the second approval must not complete it.
    ledger = Ledger(MemoryStore())
    (secret,) = await ledger.submit(
        "review-queue", "r1", SHA, [SECRET], requested_by="author"
    )
    with monkeypatch.context() as m:
        m.setattr(
            ledger_mod,
            "ENFORCED_CONDITIONS",
            {
                **ledger_mod.ENFORCED_CONDITIONS,
                "secrets/": frozenset({"timeout_ms"}),
            },
        )
        status = await ledger.decide(
            secret.id,
            "approve",
            OPS,
            decision_id="d0",
            expected_version=1,
            conditions={"timeout_ms": 1000},
        )
    assert status == "pending"
    with pytest.raises(PermissionsError) as refused:
        await ledger.decide(
            secret.id, "approve", OPS2, decision_id="d1", expected_version=2
        )
    assert refused.value.code == "invalid_request"
    assert not ledger._state.grants
