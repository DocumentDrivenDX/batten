"""Local default-allow approves everything as `local-default` and records that."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from batten.capabilities import PermissionBindingConfig, permission_drafts
from batten.permissions import (
    LOCAL_APPROVER,
    LOCAL_POLICY,
    Approver,
    Ledger,
    PermissionsError,
    Policy,
    default_allow,
)
from batten.permissions.sqlite import SqliteEventStore

SHA = "a" * 64
SETTINGS = {
    "secrets": [{"purpose": "crm-api", "description": "t"}],
    "connections": [
        {
            "id": "crm",
            "host": "api.example.com",
            "methods": ["GET"],
            "auth": {"secret": {"purpose": "crm-api"}},
        }
    ],
    "jobs": [{"id": "sync", "function": "sync-all"}],
    "model": {"aliases": [{"id": "summarize", "purpose": "p"}]},
}


def ledger(tmp_path: Path, policy: Policy) -> Ledger:
    return Ledger(
        SqliteEventStore(tmp_path / "p.db"), policy, lambda: datetime.now(UTC)
    )


async def test_every_risk_class_including_credentials_is_approved_and_recorded(
    tmp_path: Path,
):
    local = ledger(tmp_path, LOCAL_POLICY)
    drafts = permission_drafts(SETTINGS)
    grants = await default_allow(local, "review-queue", "r1", SHA, drafts)
    assert {i.key for i in grants.items} == {d.key for d in drafts}
    assert all(i.status == "approved" for i in grants.items)
    assert {d.risk for d in drafts} >= {"credential", "external", "standing", "data"}
    # Nothing expires locally.
    assert all(i.valid_until is None for i in grants.items)
    decided = [e for e in await local.events() if e.kind == "decided"]
    assert len(decided) == len(drafts)
    assert {e.actor for e in decided} == {"local-default"}
    assert await local.verify()


async def test_it_is_idempotent_and_picks_up_a_new_revision(tmp_path: Path):
    local = ledger(tmp_path, LOCAL_POLICY)
    drafts = permission_drafts(SETTINGS)
    await default_allow(local, "review-queue", "r1", SHA, drafts)
    again = await default_allow(local, "review-queue", "r1", SHA, drafts)
    assert all(i.status == "approved" for i in again.items)
    wider = permission_drafts({
        **SETTINGS,
        "model": {
            "aliases": [
                {"id": "summarize", "purpose": "p"},
                {"id": "draft", "purpose": "q"},
            ]
        },
    })
    second = await default_allow(local, "review-queue", "r2", "b" * 64, wider)
    assert all(i.status == "approved" for i in second.items)
    assert len(second.items) == len(wider)


async def test_revocation_still_works_under_default_allow(tmp_path: Path):
    local = ledger(tmp_path, LOCAL_POLICY)
    drafts = permission_drafts(SETTINGS)
    grants = await default_allow(local, "review-queue", "r1", SHA, drafts)
    host_key = "egress/host/api.example.com"
    request = next(r for r in local._state.requests.values() if r.key == host_key)
    await local.revoke(local._state.granted[request.id], "audit", LOCAL_APPROVER)
    after = await local.grants("review-queue", "r1")
    assert after.status(host_key) != "approved"
    assert grants.status(host_key) == "approved"
    assert PermissionBindingConfig(local, "review-queue", "r1", after)


async def test_a_ledger_with_the_normal_policy_refuses_default_allow(tmp_path: Path):
    strict = ledger(tmp_path, Policy())
    with pytest.raises(PermissionsError) as refused:
        await default_allow(
            strict, "review-queue", "r1", SHA, permission_drafts(SETTINGS)
        )
    assert refused.value.code == "invalid_request"
    assert await strict.grants("review-queue", "r1") is not None
    assert not any(e.kind == "requested" for e in await strict.events())


async def test_the_local_approver_cannot_decide_under_the_normal_policy(
    tmp_path: Path,
):
    strict = ledger(tmp_path, Policy())
    requests = await strict.submit(
        "review-queue",
        "r1",
        SHA,
        permission_drafts(SETTINGS),
        requested_by="author",
    )
    credential = next(r for r in requests if r.risk == "credential")
    outsider = Approver("local-default", frozenset({"local-default"}))
    with pytest.raises(PermissionsError) as refused:
        await strict.decide(
            credential.id, "approve", outsider, decision_id="x", expected_version=1
        )
    assert refused.value.code == "approval_insufficient"
