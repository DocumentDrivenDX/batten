import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from batten.capabilities import HostCapabilities, MessagingBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.messaging import (
    Limits,
    MessagingError,
    OutgoingMessage,
    for_resource,
    parse_requirements,
    payloads,
)
from batten.messaging.codecs import JsonUtf8Codec
from batten.messaging.sqlite import SqliteMessageStore

REVIEW = {
    "interface": "batten.messaging.channels/1",
    "resource": "reviews",
    "mode": "queue",
    "subscriptions": ["work"],
    "profiles": ["review-json-v1"],
    "operations": ["publish", "lookup", "receive", "ack", "retry", "reject", "extend"],
    "features": ["idempotent_publish", "delayed_retry", "extend_visibility"],
}
EVENTS = {
    **REVIEW,
    "resource": "events",
    "mode": "topic",
    "subscriptions": ["audit", "email"],
    "operations": ["publish", "receive", "ack"],
    "features": ["fanout"],
}
SETTINGS = {"messaging": [REVIEW, EVENTS]}
REASONS = frozenset({"bad-input", "try-later"})


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


def wrong(value) -> Any:
    return value


async def build(make_store, limits=Limits(), who="sam"):
    clock, gate, capture = Clock(), Gate(), Capture()
    store = await make_store(clock)
    binding = MessagingBindingConfig(
        store, {"review-json-v1": JsonUtf8Codec()}, REASONS, limits
    )
    caps = HostCapabilities(gate, capture, SETTINGS, messaging=binding)
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor(who), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture, clock


async def message(ctx, mid="m1", value=None, **kw):
    payload = await payloads(ctx).encode("review-json-v1", value or {"doc": mid})
    return OutgoingMessage(mid, payload, **kw)


async def test_publish_receive_ack_and_the_queue_is_then_empty(make_store):
    ctx, _, capture, _ = await build(make_store)
    channel = for_resource(ctx, "reviews")
    receipt = await channel.publish(
        await message(ctx, headers={"k": "v"}, correlation_id="c1")
    )
    assert receipt.deduplicated is False and receipt.dedup_until is not None
    work = channel.subscription("work")
    (delivery,) = await work.receive(limit=5, wait_ms=0, visibility_ms=1000)
    assert delivery.attempt == 1 and dict(delivery.message.headers) == {"k": "v"}
    assert await payloads(ctx).decode(delivery.message.payload) == {"doc": "m1"}
    assert delivery.message.correlation_id == "c1"
    assert not await work.receive(limit=5, wait_ms=0, visibility_ms=1000)  # leased
    done = await work.ack(delivery.receipt)
    assert done.state == "acked"
    assert (
        await work.ack(delivery.receipt)
    ).state == "acked"  # repeat returns the original
    assert ("sam", "messaging:publish:reviews", "ok", True) in capture.frames
    assert "doc" not in repr(capture.frames) and delivery.receipt not in repr(
        capture.frames
    )


async def test_competing_consumers_never_share_a_delivery(make_store):
    ctx, *_ = await build(make_store)
    channel = for_resource(ctx, "reviews")
    for n in range(6):
        await channel.publish(await message(ctx, f"m{n}"))
    work = channel.subscription("work")
    batches = await asyncio.gather(
        *(work.receive(limit=2, wait_ms=0, visibility_ms=5000) for _ in range(4))
    )
    ids = [d.message.message_id for batch in batches for d in batch]
    assert len(ids) == 6 and len(set(ids)) == 6


async def test_topic_fans_out_to_every_declared_subscription(make_store):
    ctx, *_ = await build(make_store)
    channel = for_resource(ctx, "events")
    await channel.publish(await message(ctx, "e1"))
    for name in ("audit", "email"):
        (got,) = await channel.subscription(name).receive(
            limit=1, wait_ms=0, visibility_ms=1000
        )
        assert got.message.message_id == "e1" and got.subscription == name
        await channel.subscription(name).ack(got.receipt)
    with pytest.raises(MessagingError, match="denied"):
        channel.subscription("sms")


async def test_idempotent_publish_and_lookup(make_store):
    ctx, *_ = await build(make_store)
    channel = for_resource(ctx, "reviews")
    first = await channel.publish(await message(ctx))
    again = await channel.publish(await message(ctx))
    assert again.deduplicated and again.accepted_at == first.accepted_at
    found = await channel.lookup("m1")
    assert found is not None and found.deduplicated is False
    assert await channel.lookup("nope") is None
    with pytest.raises(MessagingError, match="id_conflict"):
        await channel.publish(await message(ctx, value={"different": 1}))
    (only,) = await channel.subscription("work").receive(
        limit=9, wait_ms=0, visibility_ms=1000
    )
    assert only.message.message_id == "m1"  # one delivery, not two
    with pytest.raises(
        MessagingError, match="unsupported"
    ):  # topic without the feature
        await for_resource(ctx, "events").lookup("e1")


async def test_retry_reject_leases_and_attempt_limits(make_store):
    ctx, _, _, clock = await build(make_store, Limits(max_attempts=2))
    channel = for_resource(ctx, "reviews")
    work = channel.subscription("work")
    await channel.publish(await message(ctx))
    (first,) = await work.receive(limit=1, wait_ms=0, visibility_ms=1000)
    retried = await work.retry(first.receipt, delay_ms=5000, reason="try-later")
    assert retried.state == "retry"
    assert (
        await work.retry(first.receipt, delay_ms=5000, reason="try-later")
    ).state == "retry"
    with pytest.raises(MessagingError, match="settlement_conflict"):
        await work.ack(first.receipt)
    assert not await work.receive(limit=1, wait_ms=0, visibility_ms=1000)  # delayed
    clock.now += timedelta(seconds=6)
    (second,) = await work.receive(limit=1, wait_ms=0, visibility_ms=1000)
    assert second.attempt == 2 and second.receipt != first.receipt
    with pytest.raises(MessagingError, match="lease_lost"):  # superseded receipt
        await work.ack(first.receipt)
    clock.now += timedelta(seconds=2)  # the lease expires unsettled
    with pytest.raises(MessagingError, match="lease_lost"):
        await work.ack(second.receipt)
    assert not await work.receive(limit=1, wait_ms=0, visibility_ms=1000)  # exhausted
    await channel.publish(await message(ctx, "m2"))
    (bad,) = await work.receive(limit=1, wait_ms=0, visibility_ms=1000)
    assert (await work.reject(bad.receipt, reason="bad-input")).state == "rejected"
    with pytest.raises(MessagingError, match="invalid_request"):
        await work.reject(bad.receipt, reason="free text")


async def test_extend_never_shortens_and_is_capped_by_the_claim_lifetime(make_store):
    ctx, _, _, clock = await build(
        make_store, Limits(max_visibility_ms=2000, max_claim_lifetime_ms=3000)
    )
    channel = for_resource(ctx, "reviews")
    work = channel.subscription("work")
    await channel.publish(await message(ctx))
    (got,) = await work.receive(limit=1, wait_ms=0, visibility_ms=1000)
    short = await work.extend(got.receipt, visibility_ms=1)
    assert short.visible_until == got.visible_until
    clock.now += timedelta(milliseconds=500)
    longer = await work.extend(got.receipt, visibility_ms=2000)
    assert longer.visible_until > got.visible_until
    clock.now += timedelta(milliseconds=1000)
    with pytest.raises(
        MessagingError, match="limit_exceeded"
    ):  # past 3 s from the claim
        await work.extend(got.receipt, visibility_ms=2000)
    clock.now += timedelta(seconds=5)
    with pytest.raises(MessagingError, match="lease_lost"):
        await work.extend(got.receipt, visibility_ms=1000)


async def test_retention_expires_outstanding_work(make_store):
    limits = Limits(
        message_retention_ms=60_000,
        dedup_ms=1000,
        max_claim_lifetime_ms=60_000,
        max_visibility_ms=1000,
    )
    ctx, _, _, clock = await build(make_store, limits)
    channel = for_resource(ctx, "reviews")
    await channel.publish(await message(ctx))
    clock.now += timedelta(seconds=61)
    assert not (
        await channel.subscription("work").receive(
            limit=1, wait_ms=0, visibility_ms=100
        )
    )


async def test_bounds_and_validation_refuse_before_effects(make_store):
    ctx, gate, capture, _ = await build(
        make_store,
        Limits(max_payload_bytes=40, max_headers=1, max_pending_bytes=20, max_batch=2),
    )
    channel = for_resource(ctx, "reviews")
    work = channel.subscription("work")
    good = await message(ctx, "a", {"x": 1})
    with pytest.raises(MessagingError, match="limit_exceeded"):
        await payloads(ctx).encode("review-json-v1", {"x": "y" * 100})
    for bad, code in (
        (OutgoingMessage("bad id", good.payload), "invalid_request"),
        (OutgoingMessage("b", good.payload, {"a": "1", "b": "2"}), "invalid_request"),
        (OutgoingMessage("b", good.payload, {"bad key": "1"}), "invalid_request"),
        (
            OutgoingMessage("b", good.payload, correlation_id="no good"),
            "invalid_request",
        ),
        (
            OutgoingMessage("b", wrong(type(good.payload)("other", b"{}"))),
            "payload_unsupported",
        ),
        (
            OutgoingMessage("b", wrong(type(good.payload)("review-json-v1", b"{"))),
            "payload_invalid",
        ),
        (
            OutgoingMessage(
                "b", wrong(type(good.payload)("review-json-v1", b'{"a":1,"a":2}'))
            ),
            "payload_invalid",
        ),
    ):
        with pytest.raises(MessagingError, match=code):
            await channel.publish(bad)
    await channel.publish(good)
    await channel.publish(await message(ctx, "b", {"x": 2}))
    with pytest.raises(MessagingError, match="limit_exceeded"):  # pending bytes
        await channel.publish(await message(ctx, "c", {"x": 3}))
    for kwargs in (
        {"limit": 0, "wait_ms": 0, "visibility_ms": 1},
        {"limit": 3, "wait_ms": 0, "visibility_ms": 1},
        {"limit": 1, "wait_ms": -1, "visibility_ms": 1},
        {"limit": 1, "wait_ms": 0, "visibility_ms": 10**9},
    ):
        with pytest.raises(MessagingError, match="invalid_request"):
            await work.receive(**kwargs)
    with pytest.raises(MessagingError, match="unsupported"):
        await channel.stage(good, transaction=object())
    with pytest.raises(MessagingError, match="denied"):
        for_resource(ctx, "unknown")
    with pytest.raises(
        MessagingError, match="unsupported"
    ):  # not a declared operation of events
        await (
            for_resource(ctx, "events")
            .subscription("audit")
            .extend("x", visibility_ms=1)
        )
    gate.live = False
    with pytest.raises(MessagingError, match="denied"):
        await channel.publish(good)
    assert capture.frames[-1][2] == "denied"


async def test_wait_returns_work_that_arrives_during_the_wait(make_store):
    ctx, *_ = await build(make_store)
    channel = for_resource(ctx, "reviews")
    work = channel.subscription("work")

    async def later():
        await asyncio.sleep(0.1)
        await channel.publish(await message(ctx))

    task = asyncio.create_task(later())
    (got,) = await work.receive(limit=1, wait_ms=2000, visibility_ms=1000)
    await task
    assert got.message.message_id == "m1"


async def test_store_is_durable_and_provider_failures_are_unavailable(
    make_store, tmp_path
):
    ctx, *_ = await build(make_store)
    await for_resource(ctx, "reviews").publish(await message(ctx))
    again, *_ = await build(make_store)
    (got,) = (
        await for_resource(again, "reviews")
        .subscription("work")
        .receive(limit=1, wait_ms=0, visibility_ms=100)
    )
    assert got.message.message_id == "m1"

    class Down(SqliteMessageStore):
        async def lookup(self, requirement, message_id):
            raise OSError("down")

    caps = HostCapabilities(
        Gate(),
        Capture(),
        SETTINGS,
        messaging=MessagingBindingConfig(
            Down(tmp_path / "x.sqlite3"), {"review-json-v1": JsonUtf8Codec()}, REASONS
        ),
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("sam"), "r", 10**9, "l")
    with pytest.raises(MessagingError, match="unavailable") as caught:
        await for_resource(caps.context(scope), "reviews").lookup("m1")
    assert caught.value.effect == "unknown" and caught.value.incident_id


def test_declaration_and_admission(tmp_path):
    with pytest.raises(MessagingError, match="unsupported"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    codecs = {"review-json-v1": JsonUtf8Codec()}
    store = SqliteMessageStore(tmp_path / "m.sqlite3")
    with pytest.raises(MessagingError, match="unsupported"):  # no codec for the profile
        HostCapabilities(
            Gate(),
            Capture(),
            SETTINGS,
            messaging=MessagingBindingConfig(store, {}, REASONS),
        )
    transactional = {"messaging": [{**REVIEW, "features": ["transactional_publish"]}]}
    with pytest.raises(MessagingError, match="unsupported"):
        HostCapabilities(
            Gate(),
            Capture(),
            transactional,
            messaging=MessagingBindingConfig(store, codecs, REASONS),
        )
    for bad in (
        "x",
        [{**REVIEW, "mode": "stack"}],
        [{**REVIEW, "subscriptions": ["other"]}],
        [{**EVENTS, "features": []}],
        [{**REVIEW, "operations": ["purge"]}],
        [{**REVIEW, "extra": 1}],
        [REVIEW, REVIEW],
        [{**REVIEW, "interface": "x"}],
    ):
        with pytest.raises(MessagingError, match="invalid_request"):
            parse_requirements(bad)
    with pytest.raises(MessagingError, match="invalid_request"):
        Limits(max_visibility_ms=10, max_claim_lifetime_ms=5)


async def test_the_inflight_budget_refuses_claims_until_a_lease_is_settled(make_store):
    ctx, *_ = await build(make_store, Limits(max_inflight_per_owner=2))
    channel = for_resource(ctx, "reviews")
    work = channel.subscription("work")
    for n in range(4):
        await channel.publish(await message(ctx, f"m{n}"))
    first = await work.receive(limit=5, wait_ms=0, visibility_ms=5000)
    assert len(first) == 2  # asked for five, room for two
    with pytest.raises(MessagingError, match="limit_exceeded") as caught:
        await work.receive(limit=1, wait_ms=0, visibility_ms=5000)
    assert caught.value.effect == "none"
    await work.ack(first[0].receipt)
    (third,) = await work.receive(limit=5, wait_ms=0, visibility_ms=5000)
    assert third.message.message_id == "m2"


async def test_claims_follow_publish_order_and_attempts_count_exactly(make_store):
    ctx, _, _, clock = await build(make_store, Limits(max_attempts=3))
    channel = for_resource(ctx, "reviews")
    work = channel.subscription("work")
    for n in range(5):
        await channel.publish(await message(ctx, f"m{n}"))
    got = await work.receive(limit=5, wait_ms=0, visibility_ms=1000)
    assert [d.message.message_id for d in got] == [f"m{n}" for n in range(5)]
    for round in (2, 3):  # the leases lapse unsettled; every claim spends one attempt
        clock.now += timedelta(seconds=2)
        got = await work.receive(limit=5, wait_ms=0, visibility_ms=1000)
        assert [d.attempt for d in got] == [round] * 5
    clock.now += timedelta(seconds=2)
    assert not await work.receive(limit=5, wait_ms=0, visibility_ms=1000)


async def test_binary_and_non_ascii_content_round_trips(make_store):
    ctx, *_ = await build(make_store)
    channel = for_resource(ctx, "reviews")
    value = {"text": "caf\u00e9 \u0000 \u2603"}
    await channel.publish(
        await message(ctx, value=value, headers={"k": "v\u0000\u00e9"})
    )
    (got,) = await channel.subscription("work").receive(
        limit=1, wait_ms=0, visibility_ms=1000
    )
    assert await payloads(ctx).decode(got.message.payload) == value
    assert dict(got.message.headers) == {"k": "v\u0000\u00e9"}
