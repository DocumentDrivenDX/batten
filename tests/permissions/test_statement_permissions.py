"""A named statement's grant covers its exact text (CONTRACT-017 over CONTRACT-027)."""

from datetime import UTC, datetime

import pytest
from batten.capabilities import (
    GovernedBindingConfig,
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.capabilities._authority import PermissionGate, ScopeAuthority
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.governed import (
    GovernedError,
    Result,
    create_catalog,
    parse_settings,
    parse_statements,
    source,
    statement,
)
from batten.governed.sqlite import SqliteCatalog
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


ORDERS = "main.sales.orders"


async def narrowed(tmp_path, columns, *, declared=("id", "amount")):
    """Orders approved with `columns` in place of the declared ones, on a real catalog."""
    asked = settings("SELECT * FROM {orders} AS o")
    if declared:
        asked["governed_data"]["sources"][0]["columns"] = list(declared)
    asked["governed_data"]["sources"][0]["access"] = "write"
    ledger = Ledger(SqliteEventStore(tmp_path / "ledger.sqlite3"), Policy())
    requests = await ledger.submit(
        "review", "r1", "1" * 64, permission_drafts(asked), requested_by="author"
    )
    for r in requests:
        await ledger.decide(
            r.id,
            "approve",
            OPS,
            decision_id=f"d-{r.id}",
            expected_version=1,
            conditions={"columns": columns} if r.key == TABLE else None,
        )
    platform = SqliteCatalog(
        tmp_path / "catalog.sqlite3", {"fabricated-token": {ORDERS: "write"}}
    )
    platform.create_table(ORDERS, "id TEXT, amount REAL")
    caps = HostCapabilities(
        Gate(),
        Capture(),
        asked,
        governed=GovernedBindingConfig(platform, Tokens()),
        permissions=PermissionBindingConfig(
            ledger, "review", "r1", await ledger.grants("review", "r1")
        ),
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")
    return caps.context(scope)


async def test_a_narrowed_grant_hides_the_column_from_statements_and_queries(tmp_path):
    ctx = await narrowed(tmp_path, ["id"])
    assert (await statement(ctx, "recent").run()).columns == ("id",)
    orders = source(ctx, "orders")
    assert (await orders.query(["id"])).columns == ("id",)
    for refused in (
        orders.query(),
        orders.query(["amount"]),
        orders.query(["id"], where={"amount": 1}),
        orders.query(["id"], order_by=["-amount"]),
        orders.insert({"id": "o1", "amount": 1}),
        orders.update({"amount": 1}, where={"id": "o1"}),
        orders.delete(where={"amount": 1}),
    ):
        with pytest.raises(GovernedError, match="source_refused"):
            await refused
    assert (await orders.insert({"id": "o1"})).affected == 1


async def test_a_grant_narrowed_to_no_columns_reads_nothing(tmp_path):
    ctx = await narrowed(tmp_path, [])
    with pytest.raises(GovernedError, match="permission_denied"):
        await statement(ctx, "recent").run()
    with pytest.raises(GovernedError, match="permission_denied"):
        await source(ctx, "orders").query(["id"])


async def test_a_source_declared_without_columns_keeps_them_all(tmp_path):
    ctx = await narrowed(tmp_path, [], declared=())
    assert (await statement(ctx, "recent").run()).columns == ("id", "amount")


class Legacy:
    """An authority written before `granted` existed."""

    def __init__(self):
        self.frames = []

    async def check(self, operation):
        return None

    async def observe(self, operation, outcome, mutation):
        self.frames.append((operation, outcome))


def catalog_with(authority, platform):
    declared = settings("SELECT * FROM {orders} AS o")["governed_data"]
    return create_catalog(
        parse_settings(declared),
        platform,
        Tokens(),
        Actor("sam"),
        authority,
        parse_statements(declared),
    )


async def test_an_authority_with_only_check_and_observe_still_works():
    legacy, platform = Legacy(), Platform()
    catalog = catalog_with(legacy, platform)
    await catalog.source("orders").query(["id"])
    await catalog.statement("recent").run()
    assert platform.calls == 2
    assert legacy.frames == [
        ("governed:read:orders", "started"),
        ("governed:read:orders", "ok"),
        ("governed:statement:recent", "started"),
        ("governed:statement:recent", "ok"),
    ]


async def test_an_unexpected_error_is_not_recorded_as_ok():
    class Broken(Legacy):
        async def granted(self, operation):
            raise RuntimeError("fabricated")

    broken, platform = Broken(), Platform()
    with pytest.raises(RuntimeError):
        await catalog_with(broken, platform).source("orders").query(["id"])
    assert broken.frames == [
        ("governed:read:orders", "started"),
        ("governed:read:orders", "failed"),
    ]
    assert platform.calls == 0


async def test_a_ledger_backed_host_refuses_when_live_params_cannot_be_read():
    class StatusOnly:
        async def allowed(self, operation):
            return True

    class Unreadable(StatusOnly):
        async def params(self, operation):
            return None

    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "req-1", 10**9, "l")
    for guard in (StatusOnly(), Unreadable()):
        platform = Platform()
        authority = ScopeAuthority(
            PermissionGate(Gate(), guard), scope, Capture(), GovernedError
        )
        catalog = catalog_with(authority, platform)
        with pytest.raises(GovernedError, match="permission_denied"):
            await catalog.source("orders").query(["id"])
        with pytest.raises(GovernedError, match="permission_denied"):
            await catalog.statement("recent").run()
        assert platform.calls == 0
