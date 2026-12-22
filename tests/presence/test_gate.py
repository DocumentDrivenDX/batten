"""CONTRACT-037 conformance 1 and 2: the gate refuses a person-only call without presence."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
)
from batten.runtime import Host

ARTIFACT = ArtifactRef("decision-desk", "digest")
OPERATIONS = (Operation("approve", True, person_only=True), Operation("draft", True))
PERSON = Actor("user:reviewer@example.test", "reviewer-session")
SIGNED = {"id": "fabricated"}


class Allow:
    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed

    async def check(self, actor: Actor, operation: str) -> bool:
        return self.allowed


class Frames:
    def __init__(self) -> None:
        self.statuses: list[tuple[str, str]] = []

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None, None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.statuses.append((operation, status))


class Effects:
    def __init__(self) -> None:
        self.calls: list[OperationCall] = []

    async def prepare(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        return OperationOutcome("succeeded", call.key or "x", {})

    async def aclose(self) -> None:
        return None


class Verifier:
    def __init__(self, answer: str | None) -> None:
        self.answer, self.asked = answer, 0

    async def verify(self, call: OperationCall) -> str | None:
        self.asked += 1
        return self.answer


async def running(
    verifier: Verifier, *, allowed: bool = True
) -> tuple[Host, Effects, Frames]:
    effects, frames = Effects(), Frames()
    host = Host(
        HostConfig(ARTIFACT, OPERATIONS, 4, 2.0),
        HostServices(Allow(allowed), frames, effects, "owned", presence=verifier),
    )
    await host.start()
    assert await host.admit(ARTIFACT)
    return host, effects, frames


def test_a_person_only_operation_needs_a_verifier() -> None:
    with pytest.raises(ValueError, match="presence verifier"):
        Host(
            HostConfig(ARTIFACT, OPERATIONS, 4, 2.0),
            HostServices(Allow(), Frames(), Effects(), "owned"),
        )


def test_a_person_only_operation_takes_no_selection() -> None:
    with pytest.raises(ValueError, match="no selection"):
        Operation("approve", True, ("get_many",), person_only=True)


async def test_no_assertion_is_refused_and_nothing_runs() -> None:
    verifier = Verifier(None)
    host, effects, frames = await running(verifier)
    outcome = await host.invoke(OperationCall("approve", {"id": "c-1"}, PERSON))
    assert (outcome.status, outcome.code) == ("denied", "presence_required")
    assert effects.calls == [] and verifier.asked == 0
    assert frames.statuses == [("approve", "denied")]
    await host.aclose()


@pytest.mark.parametrize(
    "actor",
    [
        Actor(PERSON.subject, "job", "batch"),
        Actor(PERSON.subject, "server", "service"),
        Actor(PERSON.subject, PERSON.session, delegation="agent"),
    ],
)
async def test_only_an_undelegated_person_is_asked_for_presence(actor: Actor) -> None:
    verifier = Verifier(None)
    host, effects, _ = await running(verifier)
    outcome = await host.invoke(
        OperationCall("approve", {"id": "c-1"}, actor, presence=SIGNED)
    )
    assert (outcome.status, outcome.code) == ("denied", "person_only")
    assert effects.calls == [] and verifier.asked == 0
    await host.aclose()


async def test_the_verifiers_refusal_is_the_answer() -> None:
    host, effects, _ = await running(Verifier("presence_invalid"))
    outcome = await host.invoke(
        OperationCall("approve", {"id": "c-1"}, PERSON, presence=SIGNED)
    )
    assert (outcome.status, outcome.code) == ("denied", "presence_invalid")
    assert effects.calls == []
    await host.aclose()


async def test_an_admitted_assertion_runs_the_operation() -> None:
    host, effects, _ = await running(Verifier(None))
    outcome = await host.invoke(
        OperationCall("approve", {"id": "c-1"}, PERSON, presence=SIGNED)
    )
    assert outcome.status == "succeeded" and len(effects.calls) == 1
    await host.aclose()


async def test_the_roles_are_asked_first() -> None:
    verifier = Verifier(None)
    host, _, _ = await running(verifier, allowed=False)
    outcome = await host.invoke(
        OperationCall("approve", {"id": "c-1"}, PERSON, presence=SIGNED)
    )
    assert (outcome.status, outcome.code) == ("denied", "denied")
    assert verifier.asked == 0
    await host.aclose()


@pytest.mark.parametrize("phase", ["observe", "Invoke", "confirm", ""])
async def test_every_phase_needs_an_assertion(phase: str) -> None:
    verifier = Verifier(None)
    host, effects, _ = await running(verifier)
    outcome = await host.invoke(
        OperationCall(
            "approve",
            {"id": "c-1"},
            PERSON,
            key="0123456789abcdef0123456789abcdef",
            phase=phase,
        )
    )
    assert (outcome.status, outcome.code) == ("denied", "presence_required")
    assert effects.calls == [] and verifier.asked == 0
    await host.aclose()


@pytest.mark.parametrize("extra", [{"cursor": "next-page"}, {"confirmation": "yes"}])
async def test_a_cursor_or_confirmation_is_refused(extra: dict[str, str]) -> None:
    verifier = Verifier(None)
    host, effects, _ = await running(verifier)
    call = OperationCall("approve", {"id": "c-1"}, PERSON, presence=SIGNED)
    outcome = await host.invoke(replace(call, **extra))
    assert (outcome.status, outcome.code) == ("denied", "presence_unbound")
    assert effects.calls == [] and verifier.asked == 0
    await host.aclose()


async def test_a_store_outage_is_unavailable_not_a_refusal() -> None:
    host, effects, _ = await running(Verifier("presence_unavailable"))
    outcome = await host.invoke(
        OperationCall("approve", {"id": "c-1"}, PERSON, presence=SIGNED)
    )
    assert (outcome.status, outcome.code) == ("unavailable", "presence_unavailable")
    assert effects.calls == []
    await host.aclose()


async def test_other_operations_need_no_assertion() -> None:
    verifier = Verifier("presence_invalid")
    host, effects, _ = await running(verifier)
    draft = await host.invoke(OperationCall("draft", {"id": "c-1"}, PERSON))
    assert draft.status == "succeeded"
    assert verifier.asked == 0 and len(effects.calls) == 1
    await host.aclose()
