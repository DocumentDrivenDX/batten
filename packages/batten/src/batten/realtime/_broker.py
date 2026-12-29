"""Ephemeral fan-out: bounded queues, at-most-once, nothing stored (CONTRACT-023)."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol, TypeVar, runtime_checkable

from batten.contracts import Actor, outcome_of, recorded

from ._relay import Relay, RelayLost, Sent
from ._values import ChannelSpec, Limits, Message, RealtimeError, json_value

T = TypeVar("T")
Clock = Callable[[], datetime]
Validator = Callable[[object], bool]
Guard = Callable[[str], Awaitable[bool]]


class Access(Protocol):
    async def allowed(self, subject: str, channel: str) -> bool: ...


@runtime_checkable
class Admits(Protocol):
    def admit(self, specs: Sequence[ChannelSpec]) -> None: ...


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


class Subscription:
    def __init__(
        self, broker: Broker, channel: str, subject: str, size: int, person: str
    ) -> None:
        self._broker, self.channel, self.subject = broker, channel, subject
        self.person = person
        self._items: deque[Message] = deque()
        self._size, self.dropped = size, 0
        self._ready = asyncio.Event()
        self.closed = False

    def offer(self, message: Message) -> None:
        if self.closed:
            return
        if len(self._items) >= self._size:
            self._items.popleft()
            self.dropped += 1
        self._items.append(message)
        self._ready.set()

    async def receive(self, timeout: float | None = None) -> Message | None:
        while not self._items:
            if self.closed:
                return None
            self._ready.clear()
            try:
                await asyncio.wait_for(self._ready.wait(), timeout)
            except TimeoutError:
                return None
        return self._items.popleft()

    async def recheck(self) -> bool:
        return not self.closed and await self._broker.permitted(
            self.channel, self.subject
        )

    def close(self) -> None:
        self.closed = True
        self._broker.drop(self)
        self._ready.set()


class Broker:
    def __init__(
        self,
        access: Access,
        validators: Mapping[str, Validator] | None = None,
        limits: Limits = Limits(),
        clock: Clock = lambda: datetime.now(UTC),
        relay: Relay | None = None,
    ) -> None:
        self._access, self._validators = access, dict(validators or {})
        self.limits, self._clock, self._relay = limits, clock, relay
        self._guard: Guard | None = None
        self._specs: dict[str, ChannelSpec] = {}
        self._subs: dict[str, list[tuple[Subscription, str]]] = {}
        self._window: dict[str, deque[datetime]] = {}
        self._watching = False
        self._pump: asyncio.Task[None] | None = None
        self.relay_lost = 0
        if relay is not None:
            relay.attach(self._from_relay)

    def admit(self, specs: Sequence[ChannelSpec], guard: Guard | None = None) -> None:
        if isinstance(self._access, Admits):
            self._access.admit(specs)
        self._specs, self._guard = {spec.id: spec for spec in specs}, guard

    def spec(self, channel: str) -> ChannelSpec:
        spec = self._specs.get(channel)
        if spec is None:
            raise RealtimeError("unknown_channel", channel)
        return spec

    async def permitted(self, channel: str, subject: str) -> bool:
        if not await self._access.allowed(subject, channel):
            return False
        return self._guard is None or await self._guard(f"realtime:subscribe:{channel}")

    async def subscribe(
        self, channel: str, subject: str, person: str | None = None
    ) -> Subscription:
        """`subject` is checked against the channel's audience; `person`, the permanent
        id a publish `to=` names, is what the subscription is delivered by (default: `subject`)."""
        self.spec(channel)
        if not await self.permitted(channel, subject):
            raise RealtimeError("permission_denied", channel)
        key = subject if person is None else person
        held = [who for subs in self._subs.values() for _, who in subs]
        if (
            held.count(key) >= self.limits.subscribers_per_subject
            or len(held) >= self.limits.subscriptions
        ):
            raise RealtimeError("backpressure", channel)
        sub = Subscription(self, channel, subject, self.limits.queue, key)
        self._subs.setdefault(channel, []).append((sub, key))
        self._sync_watch()
        return sub

    def drop(self, sub: Subscription) -> None:
        live = [(s, who) for s, who in self._subs.get(sub.channel, []) if s is not sub]
        self._subs[sub.channel] = live
        self._sync_watch()

    @property
    def has_relay(self) -> bool:
        return self._relay is not None

    def count(self) -> int:
        return sum(len(subs) for subs in self._subs.values())

    def publish(self, spec: ChannelSpec, value: object, to: str | None) -> int:
        return self._deliver(self._take_message(spec, value, to), to)

    async def send(self, spec: ChannelSpec, value: object, to: str | None) -> Sent:
        message = self._take_message(spec, value, to)
        relayed = False
        if self._relay is not None:
            try:
                await self._relay.send(spec, value, to, limit=self.limits)
                relayed = True
            except RelayLost:
                self.relay_lost += 1
        return Sent(self._deliver(message, to), relayed)

    def _take_message(
        self, spec: ChannelSpec, value: object, to: str | None
    ) -> Message:
        check = self._validators.get(spec.payload, json_value)
        if not check(value):
            raise RealtimeError("invalid_value", spec.id)
        if (spec.scope == "user") != (to is not None):
            raise RealtimeError("invalid_request", "to")
        self._take(spec.id)
        return Message(spec.id, value, self._clock())

    def _deliver(self, message: Message, to: str | None) -> int:
        delivered = 0
        for sub, subject in list(self._subs.get(message.channel, [])):
            if to is None or subject == to:
                sub.offer(message)
                delivered += 1
        return delivered

    def _from_relay(self, message: Message, to: str | None) -> None:
        self._deliver(message, to)

    def _sync_watch(self) -> None:
        if self._relay is None:
            return
        if (self.count() > 0) == self._watching or self._pump is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._pump = loop.create_task(self._apply_watch())

    async def _apply_watch(self) -> None:
        relay = self._relay
        try:
            while relay is not None and (self.count() > 0) != self._watching:
                want = self.count() > 0
                try:
                    await relay.watch(want)
                except RelayLost:
                    self.relay_lost += 1
                self._watching = want
        finally:
            self._pump = None

    async def aclose(self) -> None:
        for subs in list(self._subs.values()):
            for sub, _ in list(subs):
                sub.close()
        if self._pump is not None:
            await asyncio.shield(self._pump)
        if self._relay is not None:
            await self._relay.aclose()

    def _take(self, channel: str) -> None:
        now = self._clock()
        window = self._window.setdefault(channel, deque())
        while (
            window and (now - window[0]).total_seconds() >= self.limits.window_seconds
        ):
            window.popleft()
        if len(window) >= self.limits.publishes:
            raise RealtimeError("backpressure", channel)
        window.append(now)


class Channel:
    def __init__(self, owner: Realtime, spec: ChannelSpec) -> None:
        self._owner, self.spec = owner, spec

    async def publish(self, value: object, *, to: str | None = None) -> int:
        return await self._owner.publish(self.spec, value, to)


class Realtime:
    def __init__(
        self,
        broker: Broker,
        actor: Actor,
        authority: Authority | None = None,
    ) -> None:
        self._broker, self._actor, self._authority = broker, actor, authority

    def channel(self, id: str) -> Channel:
        return Channel(self, self._broker.spec(id))

    async def publish(self, spec: ChannelSpec, value: object, to: str | None) -> int:
        name = f"realtime:publish:{spec.id}"
        outcome = ["ok"]
        return await self._run(
            name, lambda: self._publish(spec, value, to, outcome), outcome
        )

    async def _publish(
        self, spec: ChannelSpec, value: object, to: str | None, outcome: list[str]
    ) -> int:
        sent = await self._broker.send(spec, value, to)
        if not sent.relayed and self._broker.has_relay:
            outcome[0] = "relay_lost"
        return sent.local

    async def _run(
        self, name: str, call: Callable[[], Awaitable[T]], outcome: list[str]
    ) -> T:
        return await recorded(
            self._authority,
            name,
            True,
            call,
            RealtimeError,
            lambda error: outcome[0] if error is None else outcome_of(error),
        )


class RealtimeContext(Protocol):
    def realtime(self) -> Realtime: ...


def channel(context: RealtimeContext, id: str) -> Channel:
    return context.realtime().channel(id)


def create_realtime(
    broker: Broker, actor: Actor, authority: Authority | None = None
) -> Realtime:
    return Realtime(broker, actor, authority)
