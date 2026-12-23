"""`LocalStepUp`: a code is for one ticket, subject and session, once, and expires."""

from __future__ import annotations

import pytest
from batten.contracts import Actor
from batten.presence import LocalStepUp, PresenceRefused

PERSON = Actor("user:reviewer@example.test", "reviewer-session")


class Terminal:
    def __init__(self) -> None:
        self.codes: list[str] = []
        self.now = 0.0

    def deliver(self, subject: str, code: str) -> None:
        self.codes.append(code)

    def clock(self) -> float:
        return self.now


def step_up(terminal: Terminal) -> LocalStepUp:
    return LocalStepUp(terminal.deliver, monotonic=terminal.clock)


async def test_the_code_finishes_its_own_ticket_once() -> None:
    terminal = Terminal()
    provider = step_up(terminal)
    ticket = await provider.start(PERSON)
    assert await provider.finish(PERSON, ticket, terminal.codes[-1])
    assert not await provider.finish(PERSON, ticket, terminal.codes[-1])


@pytest.mark.parametrize(
    "actor",
    [
        Actor("user:author@example.test", PERSON.session),
        Actor(PERSON.subject, "another-session"),
    ],
    ids=["another subject", "another session"],
)
async def test_the_code_is_for_its_subject_and_session(actor: Actor) -> None:
    terminal = Terminal()
    provider = step_up(terminal)
    ticket = await provider.start(PERSON)
    assert not await provider.finish(actor, ticket, terminal.codes[-1])


async def test_the_code_expires() -> None:
    terminal = Terminal()
    provider = step_up(terminal)
    ticket = await provider.start(PERSON)
    terminal.now = 301.0
    assert not await provider.finish(PERSON, ticket, terminal.codes[-1])


async def test_another_session_cannot_push_out_the_persons_ticket() -> None:
    terminal = Terminal()
    provider = step_up(terminal)
    ticket = await provider.start(PERSON)
    code = terminal.codes[-1]
    agent = Actor(PERSON.subject, "agent-session")
    for _ in range(8):
        await provider.start(agent)
    assert await provider.finish(PERSON, ticket, code)


async def test_one_session_keeps_its_newest_tickets() -> None:
    terminal = Terminal()
    provider = step_up(terminal)
    first = await provider.start(PERSON)
    first_code = terminal.codes[-1]
    for _ in range(4):
        await provider.start(PERSON)
    assert not await provider.finish(PERSON, first, first_code)


async def test_a_subject_with_too_many_tickets_is_refused() -> None:
    terminal = Terminal()
    provider = step_up(terminal)
    for index in range(16):
        await provider.start(Actor(PERSON.subject, f"session-{index}"))
    with pytest.raises(PresenceRefused, match="step_up_busy"):
        await provider.start(PERSON)


def test_limits_must_be_positive() -> None:
    with pytest.raises(ValueError):
        LocalStepUp(Terminal().deliver, attempts=0)
