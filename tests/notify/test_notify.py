from datetime import UTC, datetime, timedelta

import pytest
from batten.capabilities import HostCapabilities, NotifyBindingConfig
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.notify import (
    ChannelBinding,
    Ledger,
    Limits,
    NotifyError,
    Template,
    channel,
    parse_channels,
)
from batten.notify.memory import MemoryDirectory, Outbox
from batten.notify.smtp import SmtpBackend

SETTINGS = {"channels": [{"id": "mail", "kind": "email", "templates": ["welcome"]}]}
TEMPLATES = {"welcome": Template("Hi $name", "Invoice $number is $state.\nThanks")}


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


def build(sends=100, fail=False, settings=SETTINGS):
    gate, capture, outbox, clock = Gate(), Capture(), Outbox(fail), Clock()
    binding = NotifyBindingConfig(
        {"mail": ChannelBinding(outbox, TEMPLATES)},
        MemoryDirectory({("sam", "email"): "sam@example.test"}),
        Ledger(Limits(sends, 60), clock),
    )
    caps = HostCapabilities(gate, capture, settings, notify=binding)
    scope = ExecutionScope(ArtifactRef("a", "d"), Actor("alex"), "req-1", 10**9, "l")
    return caps.context(scope), gate, capture, outbox, clock


VALUES = {"name": "Sam", "number": 7, "state": "paid"}


async def test_send_renders_the_template_delivers_and_audits_without_the_body():
    ctx, _, capture, outbox, _ = build()
    receipt = await channel(ctx, "mail").send("sam", "welcome", VALUES, key="k1")
    assert receipt.status == "accepted" and receipt.provider_id == "mem-1"
    (sent,) = outbox.messages
    assert (sent.address, sent.subject) == ("sam@example.test", "Hi Sam")
    assert sent.body == "Invoice 7 is paid.\nThanks"
    assert capture.frames == [("alex", "notify:send:mail:sam", "ok", True)]
    assert "example.test" not in repr(capture.frames) and "Invoice" not in repr(
        capture.frames
    )


async def test_a_repeated_key_returns_the_first_receipt_and_sends_once():
    ctx, _, _, outbox, _ = build()
    one = await channel(ctx, "mail").send("sam", "welcome", VALUES, key="k1")
    two = await channel(ctx, "mail").send("sam", "welcome", VALUES, key="k1")
    assert one == two and len(outbox.messages) == 1


async def test_refusals_carry_stable_codes():
    ctx, gate, capture, outbox, _ = build()
    mail = channel(ctx, "mail")
    with pytest.raises(NotifyError, match="unknown_channel"):
        channel(ctx, "sms")
    for template in ("other",):
        with pytest.raises(NotifyError, match="unknown_channel"):
            await mail.send("sam", template, VALUES, key="a")
    with pytest.raises(NotifyError, match="recipient_refused"):
        await mail.send("nobody", "welcome", VALUES, key="b")
    with pytest.raises(NotifyError, match="invalid_request"):
        await mail.send("sam", "welcome", {"name": "Sam"}, key="c")  # missing values
    with pytest.raises(NotifyError, match="invalid_request"):
        await mail.send("sam", "welcome", {**VALUES, "name": "a\r\nBcc: x"}, key="d")
    with pytest.raises(NotifyError, match="invalid_request"):
        await mail.send("sam", "welcome", {**VALUES, "name": {"x": 1}}, key="e")
    with pytest.raises(NotifyError, match="invalid_request"):
        await mail.send("sam", "welcome", VALUES, key="bad key")
    assert outbox.messages == []
    gate.live = False
    with pytest.raises(NotifyError, match="permission_denied"):
        await mail.send("sam", "welcome", VALUES, key="f")
    assert capture.frames[-1][2] == "permission_denied"


async def test_rate_limit_applies_per_window_and_failed_providers_are_unavailable():
    ctx, _, _, outbox, clock = build(sends=2)
    mail = channel(ctx, "mail")
    await mail.send("sam", "welcome", VALUES, key="a")
    await mail.send("sam", "welcome", VALUES, key="b")
    with pytest.raises(NotifyError, match="backpressure"):
        await mail.send("sam", "welcome", VALUES, key="c")
    clock.now += timedelta(seconds=61)
    await mail.send("sam", "welcome", VALUES, key="c")
    assert len(outbox.messages) == 3
    down, *_ = build(fail=True)
    with pytest.raises(NotifyError, match="unavailable"):
        await channel(down, "mail").send("sam", "welcome", VALUES, key="x")


def test_admission_requires_a_binding_for_every_declared_channel_and_template():
    gate, capture = Gate(), Capture()
    with pytest.raises(NotifyError, match="capability_unavailable"):
        HostCapabilities(gate, capture, SETTINGS)
    empty = NotifyBindingConfig({}, MemoryDirectory({}))
    with pytest.raises(NotifyError, match="capability_unavailable"):
        HostCapabilities(gate, capture, SETTINGS, notify=empty)
    thin = NotifyBindingConfig(
        {"mail": ChannelBinding(Outbox(), {})}, MemoryDirectory({})
    )
    with pytest.raises(NotifyError, match="capability_unavailable"):
        HostCapabilities(gate, capture, SETTINGS, notify=thin)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        "x",
        [{"id": "Mail", "kind": "email"}],
        [{"id": "m", "kind": "sms"}],
        [{"id": "m", "kind": "chat", "extra": 1}],
        [{"id": "m", "kind": "chat"}, {"id": "m", "kind": "email"}],
        [{"id": "m", "kind": "chat", "templates": ["a", "a"]}],
    ],
)
def test_bad_declarations_are_refused(bad):
    with pytest.raises(NotifyError, match="invalid_request"):
        parse_channels(bad)


async def test_smtp_backend_sends_only_email_and_maps_failures(monkeypatch):
    from batten.notify import Message

    backend = SmtpBackend("127.0.0.1", 1, "noreply@example.test", timeout=0.2)
    with pytest.raises(NotifyError, match="unavailable"):
        await backend.deliver(Message("c", "chat", "x", "s", "b"))
    with pytest.raises(NotifyError, match="unavailable"):
        await backend.deliver(Message("c", "email", "a@example.test", "s", "b"))
