"""Audiences, the ledger gate on subscribe, and a stream that ends when access is revoked."""

from __future__ import annotations

import asyncio
import json

import pytest
from batten.capabilities import HostCapabilities, RealtimeBindingConfig
from batten.capabilities._permissions import PermissionGuard
from batten.contracts import Actor
from batten.permissions import LiveGrants
from batten.realtime import (
    AudienceAccess,
    Broker,
    Limits,
    RealtimeError,
    parse_channels,
)
from batten.realtime.sse import events_route
from starlette.applications import Starlette
from test_realtime import SETTINGS, Capture, Gate, call

SPECS = parse_channels(SETTINGS["realtime"]["channels"])
PEOPLE = {"sam", "kim", "mallory"}


def access(audiences):
    return AudienceAccess(audiences, PEOPLE.__contains__)


async def test_an_application_channel_needs_an_audience_a_user_channel_does_not():
    ok = access({"invoices": frozenset({"sam"})})
    ok.admit(SPECS)
    assert await ok.allowed("sam", "invoices")
    assert not await ok.allowed("kim", "invoices")
    assert await ok.allowed("kim", "inbox")  # delivered only to `to` by the broker
    assert not await ok.allowed("nobody", "inbox")
    assert not await ok.allowed("sam", "nope")


async def test_everyone_means_every_person_the_host_admits():
    open_ = access({"invoices": "everyone"})
    open_.admit(SPECS)
    assert await open_.allowed("kim", "invoices")
    assert not await open_.allowed("stranger", "invoices")


def test_admission_refuses_a_missing_or_undeclared_audience():
    with pytest.raises(RealtimeError, match="capability_unavailable") as missing:
        access({}).admit(SPECS)
    assert "invoices" in missing.value.detail
    with pytest.raises(RealtimeError, match="capability_unavailable") as typo:
        access({"invoices": "everyone", "invoice": "everyone"}).admit(SPECS)
    assert "invoice" in typo.value.detail
    with pytest.raises(RealtimeError, match="capability_unavailable"):
        HostCapabilities(
            Gate(),
            Capture(),
            SETTINGS,
            realtime=RealtimeBindingConfig(Broker(access({}))),
        )


class Ledger:
    def __init__(self):
        self.denied: set[str] = set()
        self.asked: list[str] = []

    async def allowed(self, operation):
        self.asked.append(operation)
        return operation not in self.denied


async def test_subscribe_asks_the_ledger_under_the_channel_key():
    ledger = Ledger()
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS, ledger.allowed)
    await broker.subscribe("invoices", "sam")
    ledger.denied.add("realtime:subscribe:invoices")
    with pytest.raises(RealtimeError, match="permission_denied"):
        await broker.subscribe("invoices", "sam")
    assert ledger.asked == ["realtime:subscribe:invoices"] * 2


def test_the_subscribe_operation_maps_to_the_publish_permission_key():
    guard = PermissionGuard(LiveGrants.__new__(LiveGrants), frozenset())
    assert guard._key("realtime:subscribe:x") == "realtime/channel/x"
    assert guard._key("realtime:publish:x") == "realtime/channel/x"


async def test_a_revoked_grant_ends_an_open_stream_at_the_next_keepalive():
    ledger = Ledger()
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS, ledger.allowed)
    seen: list[tuple[str, str, str]] = []

    async def audit(actor, channel, outcome):
        seen.append((actor.subject, channel, outcome))

    route = events_route(broker, lambda r: Actor("sam"), keepalive=0.05, audit=audit)
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    assert (await sent.get())["status"] == 200
    assert (await sent.get())["body"] == b": open\n\n"
    assert broker.count() == 1
    ledger.denied.add("realtime:subscribe:invoices")
    await asyncio.wait_for(task, 2)
    assert broker.count() == 0
    assert seen == [("sam", "invoices", "ok"), ("sam", "invoices", "revoked")]
    hold.set()


async def test_a_resolve_that_raises_at_a_recheck_ends_the_stream_as_a_refusal():
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS)
    seen: list[str] = []
    asked = 0

    def resolve(_):
        nonlocal asked
        asked += 1
        if asked == 3:  # as the stream opens, then at each recheck
            raise LookupError("fabricated session store failure")
        return Actor("sam")

    async def audit(actor, channel, outcome):
        seen.append(outcome)

    route = events_route(broker, resolve, keepalive=0.05, audit=audit)
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    await asyncio.wait_for(task, 2)  # raises what escapes the route
    parts = [sent.get_nowait() for _ in range(sent.qsize())]
    assert parts[0]["status"] == 200 and not parts[-1].get("more_body")
    assert [p["body"] for p in parts[1:-1]] == [b": open\n\n", b": keepalive\n\n"]
    assert asked == 3 and seen == ["ok", "revoked"] and broker.count() == 0
    hold.set()


@pytest.mark.parametrize("when", [1, 2], ids=["at the open", "at a recheck"])
async def test_an_admitted_question_that_raises_admits_nobody(when):
    """The host's own question, whether it still admits the viewer, raising is a refusal: at
    the open a 403 with no subscription, at a recheck the end of the stream as `revoked`."""
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS)
    seen: list[str] = []
    asked = 0

    async def admitted(actor):
        nonlocal asked
        asked += 1
        if asked == when:
            raise LookupError("fabricated identity store failure")
        return True

    async def audit(actor, channel, outcome):
        seen.append(outcome)

    route = events_route(
        broker, lambda r: Actor("sam"), keepalive=0.05, audit=audit, admitted=admitted
    )
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    await asyncio.wait_for(task, 2)
    parts = [sent.get_nowait() for _ in range(sent.qsize())]
    if when == 1:
        assert parts[0]["status"] == 403 and seen == []
    else:
        assert parts[0]["status"] == 200 and seen == ["ok", "revoked"]
    assert broker.count() == 0
    hold.set()


async def test_the_route_answers_429_over_a_cap_and_audits_each_refusal():
    broker = Broker(
        access({"invoices": "everyone"}), limits=Limits(subscribers_per_subject=1)
    )
    broker.admit(SPECS)
    seen: list[str] = []

    async def audit(actor, channel, outcome):
        seen.append(outcome)

    route = events_route(broker, lambda r: Actor("sam"), keepalive=0.05, audit=audit)
    app = Starlette(routes=[route])
    first, sent, hold = await call(app, "/api/realtime/invoices")
    assert (await sent.get())["status"] == 200
    second, sent2, hold2 = await call(app, "/api/realtime/invoices")
    assert (await sent2.get())["status"] == 429
    gone, sent3, hold3 = await call(app, "/api/realtime/nope")
    assert (await sent3.get())["status"] == 404
    assert seen == ["ok", "backpressure", "unknown_channel"]
    for h in (hold, hold2, hold3):
        h.set()
    await asyncio.wait_for(first, 2)


async def test_aclose_ends_a_stream_with_a_final_comment():
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS)
    route = events_route(broker, lambda r: Actor("sam"), keepalive=5)
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    await sent.get()
    await sent.get()
    await broker.aclose()
    bodies = []
    while len(bodies) < 3:
        item = await asyncio.wait_for(sent.get(), 2)
        bodies.append(
            item.get("body", b"") if item["type"] == "http.response.body" else b""
        )
        if item.get("more_body") is False:
            break
    assert b": closed\n\n" in bodies
    await asyncio.wait_for(task, 2)
    hold.set()


async def test_a_busy_channel_is_rechecked_on_the_timer_not_only_when_idle():
    ledger = Ledger()
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS, ledger.allowed)
    route = events_route(broker, lambda r: Actor("sam"), keepalive=0.1)
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    await sent.get()
    await sent.get()
    spec = broker.spec("invoices")

    async def chatter():
        while not task.done():
            broker.publish(spec, 1, None)  # a message every few ms: receive never idles
            await asyncio.sleep(0.005)

    talking = asyncio.create_task(chatter())
    await asyncio.sleep(0.15)
    ledger.denied.add("realtime:subscribe:invoices")
    await asyncio.wait_for(task, 2)
    await talking
    hold.set()


async def test_a_resolve_that_raises_at_the_open_answers_403():
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS)
    seen: list[str] = []

    def resolve(_):
        raise LookupError("fabricated session store failure")

    async def audit(actor, channel, outcome):
        seen.append(outcome)

    route = events_route(broker, resolve, keepalive=0.05, audit=audit)
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    await asyncio.wait_for(task, 2)
    parts = [sent.get_nowait() for _ in range(sent.qsize())]
    assert parts[0]["status"] == 403
    assert json.loads(b"".join(p.get("body", b"") for p in parts[1:])) == {
        "code": "denied"
    }
    assert seen == [] and broker.count() == 0
    hold.set()


async def test_an_audit_failure_on_a_refusal_keeps_the_refusal():
    broker = Broker(
        access({"invoices": frozenset({"sam"})}),
        limits=Limits(subscribers_per_subject=1),
    )
    broker.admit(SPECS)
    attempted: list[str] = []

    async def audit(actor, channel, outcome):
        if outcome != "ok":
            attempted.append(outcome)
            raise RuntimeError("fabricated audit sink failure")

    who = {"s": Actor("sam"), "m": Actor("mallory")}
    route = events_route(
        broker,
        lambda r: who.get(r.headers.get("x-who", "")),
        keepalive=0.05,
        audit=audit,
    )
    app = Starlette(routes=[route])
    open_task, sent, hold = await call(app, "/api/realtime/invoices", [("x-who", "s")])
    assert (await sent.get())["status"] == 200
    assert (await sent.get())["body"] == b": open\n\n"
    for path, who_key, status, code in (
        ("/api/realtime/invoices", "m", 403, "permission_denied"),
        ("/api/realtime/nope", "s", 404, "unknown_channel"),
        ("/api/realtime/invoices", "s", 429, "backpressure"),
    ):
        task, out, done = await call(app, path, [("x-who", who_key)])
        await asyncio.wait_for(task, 2)
        parts = [out.get_nowait() for _ in range(out.qsize())]
        assert parts[0]["status"] == status
        assert json.loads(b"".join(p.get("body", b"") for p in parts[1:])) == {
            "code": code
        }
        done.set()
    assert attempted == ["permission_denied", "unknown_channel", "backpressure"]
    hold.set()
    await asyncio.wait_for(open_task, 2)
    assert broker.count() == 0


async def test_an_audit_failure_on_revoked_still_ends_the_stream_cleanly():
    ledger = Ledger()
    broker = Broker(access({"invoices": "everyone"}))
    broker.admit(SPECS, ledger.allowed)
    seen: list[str] = []

    async def audit(actor, channel, outcome):
        seen.append(outcome)
        if outcome == "revoked":
            raise RuntimeError("fabricated audit sink failure")

    route = events_route(broker, lambda r: Actor("sam"), keepalive=0.05, audit=audit)
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/invoices")
    assert (await sent.get())["status"] == 200
    assert (await sent.get())["body"] == b": open\n\n"
    ledger.denied.add("realtime:subscribe:invoices")
    await asyncio.wait_for(task, 2)
    parts = [sent.get_nowait() for _ in range(sent.qsize())]
    assert not parts[-1].get("more_body")
    assert seen == ["ok", "revoked"] and broker.count() == 0
    hold.set()


async def test_an_audit_failure_on_ok_closes_the_subscription_and_answers_503():
    broker = Broker(
        access({"invoices": "everyone"}), limits=Limits(subscribers_per_subject=1)
    )
    broker.admit(SPECS)
    fail_ok = True

    async def audit(actor, channel, outcome):
        if fail_ok and outcome == "ok":
            raise RuntimeError("fabricated audit sink failure")

    route = events_route(broker, lambda r: Actor("sam"), keepalive=0.05, audit=audit)
    app = Starlette(routes=[route])
    task, sent, hold = await call(app, "/api/realtime/invoices")
    await asyncio.wait_for(task, 2)
    parts = [sent.get_nowait() for _ in range(sent.qsize())]
    assert parts[0]["status"] == 503
    assert json.loads(b"".join(p.get("body", b"") for p in parts[1:])) == {
        "code": "audit_unavailable"
    }
    assert broker.count() == 0
    assert broker.publish(broker.spec("invoices"), {"id": "inv-1"}, None) == 0
    hold.set()
    fail_ok = False
    open_task, sent2, hold2 = await call(app, "/api/realtime/invoices")
    assert (await sent2.get())["status"] == 200
    hold2.set()
    await asyncio.wait_for(open_task, 2)
    assert broker.count() == 0
