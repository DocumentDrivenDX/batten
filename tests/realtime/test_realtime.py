import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from batten.capabilities import HostCapabilities, RealtimeBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.realtime import Broker, Limits, RealtimeError, channel, parse_channels
from batten.realtime.sse import events_route
from starlette.applications import Starlette

SETTINGS = {
    "realtime": {
        "channels": [
            {"id": "invoices", "payload": "invoice-event"},
            {"id": "inbox", "payload": "notice", "scope": "user"},
        ]
    }
}


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status, mutation))


class People:
    async def allowed(self, subject, channel):
        return subject != "mallory"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self):
        return self.now


def build(limits=Limits(), validators=None):
    clock, gate, capture = Clock(), Gate(), Capture()
    broker = Broker(People(), validators, limits, clock)
    caps = HostCapabilities(
        gate, capture, SETTINGS, realtime=RealtimeBindingConfig(broker)
    )
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope), broker, gate, capture, clock


async def test_application_channel_reaches_every_connected_allowed_subscriber():
    ctx, broker, _, capture, _ = build()
    one, two = (
        await broker.subscribe("invoices", "sam"),
        await broker.subscribe("invoices", "kim"),
    )
    assert (
        await channel(ctx, "invoices").publish({"id": "inv-1", "status": "paid"}) == 2
    )
    for sub in (one, two):
        message = await sub.receive(0.1)
        assert message is not None and message.value == {
            "id": "inv-1",
            "status": "paid",
        }
    assert capture.frames == [
        ("alex", "realtime:publish:invoices", "started", True),
        ("alex", "realtime:publish:invoices", "ok", True),
    ]
    assert "paid" not in repr(capture.frames)
    one.close()
    assert await channel(ctx, "invoices").publish({"x": 1}) == 1
    assert await one.receive(0.01) is None


async def test_user_channel_delivers_only_to_the_named_identity():
    ctx, broker, *_ = build()
    sam, kim = (
        await broker.subscribe("inbox", "sam"),
        await broker.subscribe("inbox", "kim"),
    )
    assert await channel(ctx, "inbox").publish({"text": "hi"}, to="sam") == 1
    assert (await sam.receive(0.1)) is not None and await kim.receive(0.01) is None
    with pytest.raises(RealtimeError, match="invalid_request"):
        await channel(ctx, "inbox").publish({"text": "hi"})
    with pytest.raises(RealtimeError, match="invalid_request"):
        await channel(ctx, "invoices").publish({"text": "hi"}, to="sam")


async def test_nothing_is_stored_and_a_slow_subscriber_loses_the_oldest():
    ctx, broker, *_ = build(Limits(queue=2))
    assert await channel(ctx, "invoices").publish({"n": 0}) == 0  # nobody connected
    late = await broker.subscribe("invoices", "sam")
    assert await late.receive(0.01) is None
    for n in range(3):
        await channel(ctx, "invoices").publish({"n": n})
    values = [
        (await late.receive(0.1)).value["n"],
        (await late.receive(0.1)).value["n"],
    ]
    assert values == [1, 2] and late.dropped == 1


async def test_refusals_carry_stable_codes():
    ctx, broker, gate, capture, clock = build(Limits(publishes=2, window_seconds=60))
    with pytest.raises(RealtimeError, match="unknown_channel"):
        channel(ctx, "nope")
    with pytest.raises(RealtimeError, match="unknown_channel"):
        await broker.subscribe("nope", "sam")
    with pytest.raises(RealtimeError, match="permission_denied"):
        await broker.subscribe("invoices", "mallory")
    with pytest.raises(RealtimeError, match="invalid_value"):
        await channel(ctx, "invoices").publish({"x": float("nan")})
    with pytest.raises(RealtimeError, match="invalid_value"):
        await channel(ctx, "invoices").publish("x" * 20000)
    await channel(ctx, "invoices").publish(1)
    await channel(ctx, "invoices").publish(2)
    with pytest.raises(RealtimeError, match="backpressure"):
        await channel(ctx, "invoices").publish(3)
    clock.now += timedelta(seconds=61)
    await channel(ctx, "invoices").publish(3)
    gate.live = False
    with pytest.raises(RealtimeError, match="permission_denied"):
        await channel(ctx, "invoices").publish(4)
    assert capture.frames[-1][2] == "permission_denied"


async def test_declared_payload_types_use_the_hosts_validator():
    ctx, *_ = build(
        validators={"invoice-event": lambda v: isinstance(v, dict) and "id" in v}
    )
    await channel(ctx, "invoices").publish({"id": 1})
    with pytest.raises(RealtimeError, match="invalid_value"):
        await channel(ctx, "invoices").publish({"nope": 1})


def test_admission_and_declaration():
    with pytest.raises(RealtimeError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    for bad in (
        "x",
        [{"id": "A", "payload": "p"}],
        [{"id": "a"}],
        [{"id": "a", "payload": "p", "scope": "world"}],
        [{"id": "a", "payload": "p"}, {"id": "a", "payload": "p"}],
        [{"id": "a", "payload": "p", "x": 1}],
    ):
        with pytest.raises(RealtimeError, match="invalid_request"):
            parse_channels(bad)
    with pytest.raises(RealtimeError, match="invalid_request"):
        HostCapabilities(Gate(), Capture(), {"realtime": [1]})


async def call(app, path, headers=()):
    """Drive the ASGI app directly so a stream can be read while it is open."""
    sent: asyncio.Queue = asyncio.Queue()
    hold = asyncio.Event()

    async def receive():
        await hold.wait()
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers],
        "server": ("test", 80),
        "client": ("127.0.0.1", 1),
        "scheme": "http",
    }
    task = asyncio.create_task(app(scope, receive, sent.put))
    return task, sent, hold


async def test_sse_route_streams_to_the_session_viewer_and_refuses_others():
    broker = Broker(People())
    broker.admit(parse_channels(SETTINGS["realtime"]["channels"]))
    who = {"a": Actor("sam"), "m": Actor("mallory")}
    route = events_route(
        broker, lambda r: who.get(r.headers.get("x-who", "")), keepalive=0.05
    )
    app = Starlette(routes=[route])
    for path, header, status in (
        ("/api/realtime/invoices", "", 403),
        ("/api/realtime/invoices", "m", 403),
        ("/api/realtime/nope", "a", 404),
    ):
        task, sent, hold = await call(app, path, [("x-who", header)])
        assert (await sent.get())["status"] == status
        hold.set()
        await task
    task, sent, hold = await call(app, "/api/realtime/invoices", [("x-who", "a")])
    start = await sent.get()
    assert start["status"] == 200
    assert (b"content-type", b"text/event-stream; charset=utf-8") in start["headers"]
    assert (await sent.get())["body"] == b": open\n\n"
    spec = broker.spec("invoices")
    assert broker.publish(spec, {"id": "inv-1"}, None) == 1
    frame = b""
    while b"inv-1" not in frame:
        frame = (await sent.get()).get("body", b"")
    assert (
        frame.startswith(b"event: message\ndata: ")
        and b'"channel": "invoices"' in frame
    )
    hold.set()  # viewer disconnects
    for _ in range(100):
        await asyncio.sleep(0.02)
        if broker.publish(spec, 1, None) == 0:
            break
    assert broker.publish(spec, 1, None) == 0
    await asyncio.wait_for(task, 2)


async def test_a_subscription_is_delivered_by_the_permanent_id_and_audience_by_the_login():
    broker = Broker(People())
    broker.admit(parse_channels(SETTINGS["realtime"]["channels"]))
    mine = await broker.subscribe("inbox", "sam", "workspace-user:1")
    other = await broker.subscribe("inbox", "kim", "workspace-user:2")
    spec = broker.spec("inbox")
    assert broker.publish(spec, {"t": 0}, "sam") == 0
    assert broker.publish(spec, {"t": 1}, "workspace-user:1") == 1
    assert (await mine.receive(0.1)) is not None and await other.receive(0.05) is None
    with pytest.raises(RealtimeError):
        await broker.subscribe("inbox", "mallory", "workspace-user:3")


async def test_a_person_the_host_can_name_no_id_for_is_refused_the_subscription():
    broker = Broker(People())
    broker.admit(parse_channels(SETTINGS["realtime"]["channels"]))
    route = events_route(
        broker,
        lambda r: Actor("sam"),
        keepalive=0.05,
        person=lambda actor: None,
    )
    task, sent, hold = await call(Starlette(routes=[route]), "/api/realtime/inbox", [])
    assert (await sent.get())["status"] == 403
    hold.set()
    await task
    assert broker.count() == 0


class Raw:
    """An authority whose check fails with something that is not a capability error."""

    def __init__(self):
        self.seen = []

    async def check(self, operation):
        raise RuntimeError("raw failure")

    async def observe(self, operation, outcome, mutation):
        self.seen.append((operation, outcome))


async def test_a_crashed_call_is_not_audited_as_ok():
    from batten.contracts import Actor
    from batten.realtime import create_realtime

    authority = Raw()
    broker = Broker(People())
    broker.admit(parse_channels(SETTINGS["realtime"]["channels"]))
    realtime = create_realtime(broker, Actor("alex"), authority)
    with pytest.raises(RuntimeError):
        await realtime.channel("invoices").publish({"a": 1})
    assert authority.seen and authority.seen[0][1] != "ok"
