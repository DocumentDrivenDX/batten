"""An in-memory relay bus: two brokers on one bus are two instances of one app.

It follows the rules a shared store relay follows: messages are ordered by a head counter,
a sender never receives its own message back, a ceiling on publishes is shared by every
instance, rows older than `retention` are purged, and an instance only sees messages sent
after it started watching. No network and no database."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from batten.realtime import ChannelSpec, Limits, Message, RealtimeError, RelayLost


@dataclass(frozen=True)
class Row:
    seq: int
    origin: int
    message: Message
    to: str | None


class MemoryRelayBus:
    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
        retention: float = 30.0,
        auto: bool = True,
    ) -> None:
        self.clock = clock or (lambda: datetime.now(UTC))
        self.retention, self.auto = retention, auto
        self.rows: list[Row] = []
        self.head = 0
        self.failing = False
        self._sent: dict[str, list[datetime]] = {}
        self.handles: list[MemoryRelay] = []

    def instance(self) -> MemoryRelay:
        handle = MemoryRelay(self, len(self.handles))
        self.handles.append(handle)
        return handle

    def purge(self) -> None:
        cutoff = self.clock() - timedelta(seconds=self.retention)
        self.rows = [r for r in self.rows if r.message.at >= cutoff]

    async def poll(self) -> None:
        for handle in self.handles:
            handle.poll()

    async def settle(self) -> None:
        """Let the brokers' watch calls finish."""
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def aclose(self) -> None:
        pass


class MemoryRelay:
    def __init__(self, bus: MemoryRelayBus, origin: int) -> None:
        self.bus, self.origin = bus, origin
        self.deliver: Callable[[Message, str | None], None] | None = None
        self.cursor: int | None = None
        self.watching: list[bool] = []
        self.closed = False

    def attach(self, deliver: Callable[[Message, str | None], None]) -> None:
        self.deliver = deliver

    async def watch(self, active: bool) -> None:
        self.watching.append(active)
        self.cursor = self.bus.head if active else None

    async def aclose(self) -> None:
        self.closed = True

    async def send(
        self, spec: ChannelSpec, value: object, to: str | None, *, limit: Limits
    ) -> None:
        bus = self.bus
        if bus.failing:
            raise RelayLost("bus down")
        now = bus.clock()
        recent = [
            at
            for at in bus._sent.get(spec.id, [])
            if (now - at).total_seconds() < limit.window_seconds
        ]
        if len(recent) >= limit.publishes:
            raise RealtimeError("backpressure", spec.id)
        bus._sent[spec.id] = [*recent, now]
        bus.head += 1
        bus.rows.append(Row(bus.head, self.origin, Message(spec.id, value, now), to))
        bus.purge()
        if bus.auto:
            await bus.poll()

    def poll(self) -> None:
        if self.cursor is None or self.deliver is None:
            return
        rows = [r for r in self.bus.rows if r.seq > self.cursor]
        for row in rows:
            if row.origin != self.origin:
                self.deliver(row.message, row.to)
        self.cursor = max([self.cursor, *(r.seq for r in rows)])
