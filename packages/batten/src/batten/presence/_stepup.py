"""Step-up providers: proof of a fresh sign-in before enrollment (CONTRACT-037 rule 5)."""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import Actor
from batten.presence._values import hashed


class StepUp(Protocol):
    async def start(self, actor: Actor) -> str:
        """Begin a fresh sign-in for `actor`; the ticket names it."""
        ...

    async def finish(self, actor: Actor, ticket: str, proof: str) -> bool:
        """Whether the sign-in named by `ticket` was finished by `actor`'s own session."""
        ...


@dataclass
class _Ticket:
    subject: str
    session: bytes
    code: bytes
    until: float
    started: float
    attempts: int


class LocalStepUp:
    """The local host's stand-in for an IdP step-up. `start` hands a one-time code to
    `deliver(subject, code)`, which the operator's terminal shows; `finish` compares it.
    It shows the shape of a step-up; it is not a production control (SD-036 3.5)."""

    def __init__(
        self,
        deliver: Callable[[str, str], None],
        *,
        seconds: float = 300.0,
        attempts: int = 5,
        per_subject: int = 4,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        if seconds <= 0 or attempts < 1 or per_subject < 1:
            raise ValueError("positive step-up limits required")
        self._deliver, self._seconds, self._attempts = deliver, seconds, attempts
        self._per_subject, self._monotonic = per_subject, monotonic
        self._tickets: dict[str, _Ticket] = {}

    async def start(self, actor: Actor) -> str:
        now = self._monotonic()
        self._tickets = {k: t for k, t in self._tickets.items() if t.until > now}
        mine = sorted(
            (k for k, t in self._tickets.items() if t.subject == actor.subject),
            key=lambda k: self._tickets[k].started,
        )
        for key in mine[: max(0, len(mine) - self._per_subject + 1)]:
            del self._tickets[key]
        ticket, code = secrets.token_urlsafe(16), secrets.token_urlsafe(12)
        self._tickets[ticket] = _Ticket(
            actor.subject,
            hashed(actor.session or ""),
            hashed(code),
            now + self._seconds,
            now,
            self._attempts,
        )
        self._deliver(actor.subject, code)
        return ticket

    async def finish(self, actor: Actor, ticket: str, proof: str) -> bool:
        found = self._tickets.get(ticket)
        if found is None or found.until <= self._monotonic():
            self._tickets.pop(ticket, None)
            return False
        same = (
            found.subject == actor.subject
            and hmac.compare_digest(found.session, hashed(actor.session or ""))
            and hmac.compare_digest(found.code, hashed(proof))
        )
        found.attempts -= 1
        if same or found.attempts <= 0:
            del self._tickets[ticket]
        return same
