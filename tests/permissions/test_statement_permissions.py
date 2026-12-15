"""A named statement's grant covers its exact text (CONTRACT-017 over CONTRACT-027)."""

from datetime import UTC, datetime

import pytest
from batten.capabilities import (
    GovernedBindingConfig,
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import GovernedError, Result, statement
from batten.permissions import Approver, Ledger, Policy
from batten.permissions.sqlite import SqliteEventStore

OPS = Approver("ops", frozenset({"operator"}))
KEY, TABLE = "governed/statement/recent", "governed/table/orders"


def settings(text):
    return {
        "governed_data": {
            "sources": [
                {"id": "orders", "table": "main.sales.orders", "access": "read"}
            ],
            "statements": [{"id": "recent", "text": text}],
        }
    }


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    async def capture(self, actor, operation, invocation, status, mutation):
        return None


class Tokens:
    async def credential(self, actor):
        return "fabricated-token"


class Platform:
    calls = 0

    async def execute(self, credential, operation):
        self.calls += 1
        return Result("fake", datetime.now(UTC))


async def submit(ledger, revision, text):
    return await ledger.submit(
        "review",
        revision,
        revision[-1] * 64,
        permission_drafts(settings(text)),
        requested_by="author",
        carry=True,
    )


async def approve(ledger, requests):
    for r in requests:
        await ledger.decide(
            r.id, "approve", OPS, decision_id=f"d-{r.id}", expected_version=1
        )


async def test_a_changed_text_needs_a_new_approval_and_a_revoked_table_stops_it(
    tmp_path,
):
    ledger = Ledger(SqliteEventStore(tmp_path / "ledger.sqlite3"), Policy())
    text = "SELECT * FROM {orders} AS o"
    await approve(ledger, await submit(ledger, "r1", text))
    await submit(ledger, "r2", text)
    same = await ledger.grants("review", "r2")
    assert (same.status(KEY), same.status(TABLE)) == ("approved", "approved")

    await submit(ledger, "r3", text + " ORDER BY o.id")
    changed = await ledger.grants("review", "r3")
    assert (changed.status(KEY), changed.status(TABLE)) == ("pending", "approved")

    platform = Platform()
    caps = HostCapabilities(
        Gate(),
        Capture(),
        settings(text),
        governed=GovernedBindingConfig(platform, Tokens()),
        permissions=PermissionBindingConfig(ledger, "review", "r2", same),
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")
    recent = statement(caps.context(scope), "recent")
    await recent.run()
    assert platform.calls == 1
    listed = await ledger.listing("review")
    grant = next(
        i.grant
        for i in listed
        if i.grant and (i.request.key, i.request.revision) == (TABLE, "r2")
    )
    await ledger.revoke(grant, "no longer shared", OPS)
    with pytest.raises(GovernedError, match="permission_"):
        await recent.run()
    assert platform.calls == 1
