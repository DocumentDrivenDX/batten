import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from batten.permissions import (
    Approver,
    Draft,
    Ledger,
    LiveGrants,
    MemoryStore,
    PermissionsError,
    Policy,
    Rule,
    holds,
    narrows,
)
from batten.permissions.sqlite import SqliteEventStore

SHA = "a" * 64
SHA2 = "b" * 64
OPS = Approver("ops", frozenset({"operator"}))
OPS2 = Approver("ops2", frozenset({"operator", "secret-owner"}))
OWNER = Approver("dana", frozenset({"owner:governed/table/orders"}))
HOST = Draft(
    "egress/host/api.example.com",
    {"methods": ["GET", "POST"], "timeout_ms": 5000},
    True,
    "external",
)
SEND = Draft(
    "secrets/send/crm-api@api.example.com", {"purpose": "crm-api"}, True, "credential"
)
TABLE = Draft("governed/table/orders", {"columns": ["id", "total"]}, True, "data")
CHANNEL = Draft("realtime/channel/updates", {}, False, "routine")


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


def build(store=None, policy=Policy()):
    clock = Clock()
    return Ledger(store or MemoryStore(), policy, clock), clock


async def submit(ledger, drafts, revision="r1", sha=SHA, **kw):
    kw.setdefault("requested_by", "author")
    return await ledger.submit("review-queue", revision, sha, drafts, **kw)


def code(error: pytest.ExceptionInfo[PermissionsError]) -> str:
    return error.value.code


async def test_submit_is_idempotent_and_requests_start_pending():
    ledger, _ = build()
    first = await submit(ledger, [HOST, CHANNEL])
    assert [r.risk for r in first] == ["external", "routine"]
    assert (await submit(ledger, [HOST, CHANNEL])) == first
    assert len(await ledger.events(0, 100)) == 2
    grants = await ledger.grants("review-queue", "r1")
    assert [(i.key, i.status) for i in grants.items] == [
        ("egress/host/api.example.com", "pending"),
        ("realtime/channel/updates", "pending"),
    ]
    assert [i.key for i in grants.unmet()] == [
        "egress/host/api.example.com"
    ]  # the optional one is not unmet


async def test_decisions_grant_exactly_what_was_reviewed_and_only_narrow():
    ledger, clock = build()
    (host,) = await submit(ledger, [HOST])
    pending = await ledger.pending(OPS)
    assert [(p.request.key, p.version, p.previous) for p in pending] == [
        (host.key, 1, None)
    ]
    with pytest.raises(PermissionsError) as widened:
        await ledger.decide(
            host.id,
            "approve",
            OPS,
            decision_id="d0",
            expected_version=1,
            conditions={"methods": ["GET", "POST", "DELETE"]},
        )
    assert code(widened) == "invalid_request"
    with pytest.raises(PermissionsError) as stale:
        await ledger.decide(
            host.id, "approve", OPS, decision_id="d1", expected_version=7
        )
    assert code(stale) == "approval_conflict"
    status = await ledger.decide(
        host.id,
        "approve",
        OPS,
        decision_id="d1",
        expected_version=1,
        conditions={"methods": ["GET"]},
    )
    assert status == "approved"
    assert (
        await ledger.decide(
            host.id, "approve", OPS, decision_id="d1", expected_version=1
        )
        == "approved"
    )
    grant = (await ledger.grants("review-queue", "r1")).items[0]
    assert (
        grant.status == "approved"
        and grant.valid_until == (clock.now + timedelta(days=90)).isoformat()
    )
    state = ledger._state  # the narrowed parameters are what was granted
    assert next(iter(state.grants.values())).params == {
        "methods": ["GET"],
        "timeout_ms": 5000,
    }
    assert narrows({"a": [1, 2]}, {"a": [1]}) and not narrows({"a": [1]}, {"a": [1, 2]})
    assert not narrows({"a": 1}, {"b": 1})
    assert not narrows({"a": True}, {"a": False})


async def test_nobody_approves_their_own_request_or_outside_their_role():
    ledger, _ = build()
    (host, table) = await submit(
        ledger, [HOST, TABLE], requested_by="mallory", authors=["mallory2"]
    )
    for who in ("mallory", "mallory2"):
        with pytest.raises(PermissionsError) as caught:
            await ledger.decide(
                host.id,
                "approve",
                Approver(who, frozenset({"operator"})),
                decision_id=f"x-{who}",
                expected_version=1,
            )
        assert code(caught) == "approval_self"
    with pytest.raises(PermissionsError) as wrong:
        await ledger.decide(
            host.id, "approve", OWNER, decision_id="o", expected_version=1
        )
    assert code(wrong) == "approval_insufficient"
    assert (
        await ledger.decide(
            table.id, "approve", OWNER, decision_id="t", expected_version=1
        )
        == "approved"
    )
    other = Approver("eve", frozenset({"owner:governed/table/payroll"}))
    with pytest.raises(PermissionsError) as scoped:
        await ledger.decide(
            table.id, "deny", other, decision_id="e", expected_version=2
        )
    assert code(scoped) == "approval_insufficient"
    assert await ledger.pending(OWNER) == ()


async def test_an_owner_role_stops_at_its_own_key_boundary():
    ledger, _ = build()
    (table, child, sibling) = await submit(
        ledger,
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
    assert code(refused) == "approval_insufficient"
    assert await ledger.pending(OWNER) == ()


async def test_credentials_need_two_distinct_approvers_and_deny_is_final():
    ledger, _ = build()
    (send,) = await submit(ledger, [SEND])
    assert (
        await ledger.decide(
            send.id, "approve", OPS, decision_id="a", expected_version=1
        )
        == "pending"
    )
    with pytest.raises(PermissionsError) as again:
        await ledger.decide(
            send.id, "approve", OPS, decision_id="a2", expected_version=2
        )
    assert code(again) == "approval_conflict"  # the same person cannot count twice
    assert (
        await ledger.decide(
            send.id, "approve", OPS2, decision_id="b", expected_version=2
        )
        == "approved"
    )
    (denied,) = await submit(
        ledger, [Draft("model/alias/summarize", {}, True, "data")], revision="r2"
    )
    assert (
        await ledger.decide(denied.id, "deny", OPS, decision_id="n", expected_version=1)
        == "denied"
    )
    with pytest.raises(PermissionsError) as late:
        await ledger.decide(
            denied.id, "approve", OPS2, decision_id="m", expected_version=2
        )
    assert code(late) == "approval_conflict"


async def test_revoke_and_expiry_take_effect_at_the_next_read():
    ledger, clock = build()
    (host,) = await submit(ledger, [HOST])
    await ledger.decide(host.id, "approve", OPS, decision_id="d", expected_version=1)
    live = LiveGrants(ledger, "review-queue", "r1")
    assert await live.allowed(host.key)
    clock.now += timedelta(days=91)
    assert await live.status(host.key) == "expired" and not await live.allowed(host.key)
    clock.now -= timedelta(days=91)
    grant_id = next(iter(ledger._state.grants))
    await ledger.revoke(grant_id, "left the company", OPS)
    await ledger.revoke(grant_id, "again", OPS)  # idempotent
    assert await live.status(host.key) == "revoked"
    assert await live.status("egress/host/nope.example.com") == "absent"
    with pytest.raises(PermissionsError):
        await ledger.revoke(grant_id, "x", Approver("nobody"))


async def test_a_new_revision_withdraws_dropped_asks_and_carries_identical_grants():
    ledger, _ = build()
    (host, table) = await submit(ledger, [HOST, TABLE])
    await ledger.decide(host.id, "approve", OPS, decision_id="d", expected_version=1)
    (host2, new) = await submit(
        ledger, [HOST, CHANNEL], revision="r2", sha=SHA2, carry=True
    )
    assert host2.id != host.id
    second = await ledger.grants("review-queue", "r2")
    assert {i.key: i.status for i in second.items} == {
        host.key: "approved",
        new.key: "pending",
    }
    first = await ledger.grants("review-queue", "r1")
    assert {i.key: i.status for i in first.items} == {
        host.key: "approved"
    }  # table: withdrawn
    wide = Draft(
        HOST.key,
        {"methods": ["GET", "POST", "DELETE"], "timeout_ms": 5000},
        True,
        "external",
    )
    (widened,) = await submit(ledger, [wide], revision="r3", sha="c" * 64, carry=True)
    assert (await ledger.grants("review-queue", "r3")).status(HOST.key) == "pending"
    (shown,) = await ledger.pending(OPS)
    assert shown.request.id == widened.id and shown.previous == {
        "methods": ["GET", "POST"],
        "timeout_ms": 5000,
    }
    assert table.id not in {p.request.id for p in await ledger.pending(OPS)}


async def test_envelopes_approve_routine_deny_always_and_never_approve_credentials():
    ledger, _ = build()
    with pytest.raises(PermissionsError):
        await ledger.add_envelope(
            "e", "*", "approve", Approver("x", frozenset({"owner"}))
        )
    await ledger.add_envelope("hosts", "egress/host/*.example.com", "approve", OPS)
    await ledger.add_envelope("ban", "egress/host/169.254.169.254", "deny", OPS)
    await ledger.add_envelope("creds", "secrets/*", "approve", OPS)
    meta = Draft("egress/host/169.254.169.254", {}, True, "external")
    got = await submit(ledger, [HOST, meta, SEND, CHANNEL])
    state = await ledger.grants("review-queue", "r1")
    assert {i.key: i.status for i in state.items} == {
        HOST.key: "approved",
        meta.key: "denied",
        SEND.key: "pending",
        CHANNEL.key: "pending",
    }
    assert any(
        d.approver.startswith("policy:hosts@1") for d in ledger._state.decided.values()
    )
    refused = next(r for r in got if r.key == meta.key)
    with pytest.raises(PermissionsError):  # no approver overrides a deny envelope
        await ledger.decide(
            refused.id, "approve", OPS, decision_id="z", expected_version=2
        )
    bumped = await ledger.add_envelope(
        "hosts", "egress/host/*.example.org", "approve", OPS
    )
    assert bumped.revision == 2


async def test_limits_validation_and_inert_text():
    ledger, _ = build(policy=Policy(max_open=2))
    await submit(ledger, [HOST, CHANNEL])
    with pytest.raises(PermissionsError) as many:
        await submit(ledger, [TABLE], revision="r2", sha=SHA2)
    assert code(many) == "request_limit"
    for bad in (
        Draft("nope", {}, True, "data"),
        Draft(HOST.key, {}, True, "weird"),
        Draft(HOST.key, {"x": float("nan")}, True, "data"),
    ):
        with pytest.raises(PermissionsError) as caught:
            await submit(ledger, [bad])
        assert code(caught) == "invalid_request"
    with pytest.raises(PermissionsError):
        await submit(ledger, [HOST, HOST])
    with pytest.raises(PermissionsError):
        await ledger.submit("bad app", "r", SHA, [HOST], requested_by="a")
    loud = Draft(
        "realtime/channel/zzz",
        {},
        True,
        "routine",
        "\x1b[31mAPPROVE ME\x00" + "x" * 5000,
    )
    (req,) = await ledger.submit("other", "r1", SHA, [loud], requested_by="a")
    assert (
        "\x1b" not in req.rationale
        and "\x00" not in req.rationale
        and len(req.rationale) <= 1000
    )
    with pytest.raises(PermissionsError) as unknown:
        await ledger.decide(
            "0" * 64, "approve", OPS, decision_id="q", expected_version=1
        )
    assert code(unknown) == "unknown_request"
    with pytest.raises(PermissionsError) as outcome:
        await ledger.decide(req.id, "maybe", OPS, decision_id="q", expected_version=1)
    assert code(outcome) == "invalid_request"


async def test_withdraw_marks_pending_requests_and_ignores_decided_ones():
    ledger, _ = build()
    (host, chan) = await submit(ledger, [HOST, CHANNEL])
    await ledger.decide(host.id, "approve", OPS, decision_id="d", expected_version=1)
    await ledger.withdraw(chan.id, "author")
    await ledger.withdraw(host.id, "author")
    status = {
        i.key: i.status for i in (await ledger.grants("review-queue", "r1")).items
    }
    assert status == {host.key: "approved"}
    with pytest.raises(PermissionsError):
        await ledger.withdraw("0" * 64, "author")


async def test_the_log_is_durable_chained_and_detects_tampering(tmp_path: Path):
    path = tmp_path / "ledger.db"
    ledger, _ = build(SqliteEventStore(path))
    (host,) = await submit(ledger, [HOST])
    await ledger.decide(host.id, "approve", OPS, decision_id="d", expected_version=1)
    assert await ledger.verify()
    reopened = Ledger(SqliteEventStore(path), Policy(), Clock())
    assert (await reopened.grants("review-queue", "r1")).status(HOST.key) == "approved"
    import sqlite3

    db = sqlite3.connect(path)
    db.execute("UPDATE events SET actor = 'someone-else' WHERE seq = 2")
    db.commit()
    db.close()
    assert not await Ledger(SqliteEventStore(path), Policy(), Clock()).verify()


async def test_concurrent_writers_never_fork_the_history(tmp_path: Path):
    path = tmp_path / "ledger.db"
    one, _ = build(SqliteEventStore(path))
    two, _ = build(SqliteEventStore(path))
    drafts = [Draft(f"realtime/channel/c{n}", {}, True, "routine") for n in range(4)]
    await asyncio.gather(
        one.submit("a", "r1", SHA, drafts[:2], requested_by="x"),
        two.submit("b", "r1", SHA, drafts[2:], requested_by="y"),
        one.submit("c", "r1", SHA, drafts[:1], requested_by="z"),
    )
    assert await one.verify()
    assert [e.seq for e in await one.events(0, 100)] == list(range(1, 6))


async def test_unreadable_ledger_fails_closed(tmp_path: Path):
    ledger, _ = build(SqliteEventStore(tmp_path / "missing" / "ledger.db"))
    with pytest.raises(PermissionsError) as caught:
        await submit(ledger, [HOST])
    assert code(caught) == "ledger_unavailable"
    live = LiveGrants(ledger, "review-queue", "r1")
    assert await live.status(HOST.key) == "unavailable" and not await live.allowed(
        HOST.key
    )
    assert Rule(frozenset({"operator"})).approvers == 1


class SlowStore:
    """Yields on every read, as a store that waits on a thread or a socket does."""

    def __init__(self, inner):
        self.inner = inner

    async def read(self, after, limit):
        await asyncio.sleep(0)
        return await self.inner.read(after, limit)

    async def append(self, expected, events):
        await self.inner.append(expected, events)


async def test_concurrent_loads_apply_each_event_once():
    store = MemoryStore()
    writer, _ = build(store)
    (host,) = await submit(writer, [HOST])
    reader, _ = build(SlowStore(store))
    await asyncio.gather(reader.grants("review-queue", "r1"), reader.pending(OPS))
    fresh, _ = build(store)
    expected = await fresh.pending(OPS)
    assert [p.version for p in await reader.pending(OPS)] == [
        p.version for p in expected
    ]
    assert host.id in {p.request.id for p in await reader.pending(OPS)}


async def test_late_append_response_does_not_project_events_twice():
    committed, resume = asyncio.Event(), asyncio.Event()

    class DelayedAppend(MemoryStore):
        async def append(self, expected, events):
            await super().append(expected, events)
            if expected == 0:
                committed.set()
                await resume.wait()

    store = DelayedAppend()
    ledger, _ = build(store)
    earlier = asyncio.create_task(submit(ledger, [HOST]))
    try:
        await asyncio.wait_for(committed.wait(), timeout=5)
        (before,) = await ledger.pending(OPS)
    finally:
        resume.set()
        await earlier
    (after,) = await ledger.pending(OPS)
    assert after.request.id == before.request.id
    assert after.version == before.version == 1


async def test_a_gap_in_the_log_is_unavailable_not_applied():
    store = MemoryStore()
    writer, _ = build(store)
    await submit(writer, [HOST, TABLE])
    store._events.pop(0)
    reader, _ = build(store)
    with pytest.raises(PermissionsError) as caught:
        await reader.grants("review-queue", "r1")
    assert code(caught) == "ledger_unavailable"


class Broken:
    """A store whose failures are not OSError, such as a database driver's."""

    async def read(self, after, limit):
        raise RuntimeError("driver text that must not escape")

    async def append(self, expected, events):
        raise RuntimeError("driver text that must not escape")


async def test_any_store_failure_is_ledger_unavailable():
    ledger, _ = build(Broken())
    with pytest.raises(PermissionsError) as caught:
        await ledger.grants("review-queue", "r1")
    assert code(caught) == "ledger_unavailable"
    live = LiveGrants(ledger, "review-queue", "r1")
    assert await live.status(HOST.key) == "unavailable"
    appends, _ = build(Appends())
    with pytest.raises(PermissionsError) as caught:
        await submit(appends, [HOST])
    assert code(caught) == "ledger_unavailable"


class Appends(MemoryStore):
    async def append(self, expected, events):
        raise RuntimeError("driver text that must not escape")
