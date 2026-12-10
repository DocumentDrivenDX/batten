"""In-memory directory, outbox and send ledger for tests and the local host's default."""

from __future__ import annotations

import hashlib
import secrets
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from batten.notify import Limits, Message, NotifyError, Receipt, Reservation

__all__ = ["MemoryDirectory", "MemorySendLedger", "Outbox"]

Clock = Callable[[], datetime]


class MemoryDirectory:
    """`addresses` maps `(recipient, kind)` to an address."""

    def __init__(self, addresses: Mapping[tuple[str, str], str]) -> None:
        self._addresses = dict(addresses)

    async def address(self, recipient: str, kind: str) -> str | None:
        return self._addresses.get((recipient, kind))


class Outbox:
    """A backend that keeps what it was asked to deliver."""

    def __init__(self, fail: bool = False) -> None:
        self.messages: list[Message] = []
        self.fail = fail

    async def deliver(self, message: Message) -> str:
        if self.fail:
            raise RuntimeError("provider down")
        self.messages.append(message)
        return f"mem-{len(self.messages)}"


@dataclass
class _Entry:
    fingerprint: str
    recipient: str
    token: str
    claimed_until: datetime
    receipt: Receipt | None = None


def _fingerprint(recipient: str, template: str) -> str:
    return hashlib.sha256(f"{recipient}\0{template}".encode()).hexdigest()


class MemorySendLedger:
    """Idempotency keys, leases and ceilings in process memory.

    A restart forgets keys, so a retry across a restart can send again; use a durable
    ledger when more than one instance or a restart must not resend. No method awaits, so
    on one event loop each call is atomic. Windows slide."""

    def __init__(
        self,
        clock: Clock = lambda: datetime.now(UTC),
        capacity: int = 10_000,
    ) -> None:
        self._clock, self._capacity = clock, capacity
        self._keys: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
        self._windows: dict[tuple[str, str, float], deque[datetime]] = {}

    async def claim(
        self,
        channel: str,
        key: str,
        recipient: str,
        template: str,
        limits: Limits,
        lease_seconds: float,
    ) -> Receipt | Reservation:
        now = self._clock()
        fingerprint = _fingerprint(recipient, template)
        entry = self._keys.get((channel, key))
        if entry is not None:
            if entry.fingerprint != fingerprint:
                raise NotifyError("invalid_request", "key")
            if entry.receipt is not None:
                return entry.receipt
            if entry.claimed_until >= now:
                raise NotifyError("backpressure", "in_flight")
        windows = [
            (channel, "", limits.window_seconds, limits.sends),
            *(
                [
                    (
                        channel,
                        f"r:{recipient}",
                        limits.window_seconds,
                        limits.per_recipient,
                    )
                ]
                if limits.per_recipient is not None
                else []
            ),
            *(
                [(channel, "", 86_400.0, limits.daily)]
                if limits.daily is not None
                else []
            ),
        ]
        for name, subject, seconds, count in windows:
            queue = self._windows.setdefault((name, subject, seconds), deque())
            self._expire(queue, now, seconds)
            if len(queue) >= count:
                raise NotifyError("backpressure", channel)
        for name, subject, seconds, _ in windows:
            self._windows[(name, subject, seconds)].append(now)
        token = secrets.token_hex(16)
        self._keys[(channel, key)] = _Entry(
            fingerprint, recipient, token, now + timedelta(seconds=lease_seconds)
        )
        self._keys.move_to_end((channel, key))
        self._evict()
        return Reservation(channel, key, recipient, token)

    @staticmethod
    def _expire(queue: deque[datetime], now: datetime, seconds: float) -> None:
        while queue and (now - queue[0]).total_seconds() >= seconds:
            queue.popleft()

    async def commit(self, reservation: Reservation, provider_id: str) -> Receipt:
        entry = self._keys.get((reservation.channel, reservation.key))
        if entry is None or entry.token != reservation.token:
            raise NotifyError("unavailable", reservation.channel)
        if entry.receipt is None:
            entry.receipt = Receipt(
                reservation.channel,
                reservation.recipient,
                reservation.key,
                "accepted",
                provider_id,
                self._clock(),
            )
        return entry.receipt

    async def release(self, reservation: Reservation) -> None:
        entry = self._keys.get((reservation.channel, reservation.key))
        if (
            entry is not None
            and entry.token == reservation.token
            and entry.receipt is None
        ):
            del self._keys[(reservation.channel, reservation.key)]

    def _evict(self) -> None:
        for name in list(self._keys):
            if len(self._keys) <= self._capacity:
                break
            if self._keys[name].receipt is not None:
                del self._keys[name]
