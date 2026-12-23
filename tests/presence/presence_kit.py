"""A presence service, a step-up code sink and a person for the presence tests."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from authenticator import SoftAuthenticator
from batten.contracts import Actor, audit_facts
from batten.presence import LocalStepUp, Presence, RelyingParty
from batten.presence.memory import MemoryCredentialStore

APPLICATION = "decision-desk"
ORIGIN = "http://127.0.0.1:8830"
RP = RelyingParty("127.0.0.1", "Decision desk", ORIGIN)
PERSON = Actor("user:reviewer@example.test", "reviewer-session")
OTHER = Actor("user:author@example.test", "author-session")


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


@dataclass
class Records:
    """Audit captures, step-up codes sent to the person's own terminal, and notices."""

    frames: list[tuple[str, str, str]] = field(default_factory=list)
    codes: dict[str, list[str]] = field(default_factory=dict)
    notices: list[tuple[str, str, str]] = field(default_factory=list)
    details: list[tuple[str, str, str | None, dict[str, object]]] = field(
        default_factory=list
    )

    def deliver(self, subject: str, code: str) -> None:
        self.codes.setdefault(subject, []).append(code)

    def code(self, subject: str) -> str:
        return self.codes[subject][-1]

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.frames.append((actor.subject, operation, status))
        facts = audit_facts()
        self.details.append((
            operation,
            status,
            facts.code if facts else None,
            dict(facts.attributes) if facts else {},
        ))

    def notice(self, event: str, subject: str, credential: str) -> None:
        self.notices.append((event, subject, credential))

    def coded(self, operation: str) -> list[tuple[str, str | None]]:
        return [(d[1], d[2]) for d in self.details if d[0] == operation]


def presence_kit() -> tuple[Presence, MemoryCredentialStore, Records, Clock]:
    store, records, clock = MemoryCredentialStore(), Records(), Clock()
    presence = Presence(
        application=APPLICATION,
        relying_party=RP,
        store=store,
        step_up=LocalStepUp(records.deliver),
        observations=records,
        notice=records.notice,
        now=clock,
    )
    return presence, store, records, clock


async def enroll(
    presence: Presence, records: Records, actor: Actor = PERSON
) -> SoftAuthenticator:
    ticket = await presence.start_step_up(actor)
    grant = await presence.finish_step_up(actor, ticket, records.code(actor.subject))
    authenticator = SoftAuthenticator(RP.id, ORIGIN)
    options = await presence.registration_options(actor, grant)
    await presence.register(actor, grant, authenticator.create(options))
    return authenticator
