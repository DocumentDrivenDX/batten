"""CONTRACT-033 policy composition 2: every gate asks whether the host still admits the person."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest
from agent_support import (
    ARTIFACT,
    OPERATIONS,
    Desk,
    Frames,
    People,
    agent_runtime,
    agent_settings,
)
from batten.contracts import Actor, HostConfig, HostServices, Identity
from batten.runtime import Host, create_host
from tether.client import ExecutionDenied, ModelResponse
from tether.models.testing import ScriptedModel

AGENT = "desk-assistant"
ADA = Actor("ada", "s1")
REFUSAL = "agent:refusal:unknown"


class Standing(People):
    """People, and an answer to whether one is still admitted."""

    def __init__(self, answer: Callable[[Actor], bool]) -> None:
        super().__init__(["ada"])
        self.answer, self.asked = answer, 0

    async def still_admitted(self, actor: Actor) -> bool:
        self.asked += 1
        return self.answer(actor)


async def host(identity: Identity, frames: Frames) -> Host:
    made = create_host(
        HostConfig(ARTIFACT, OPERATIONS, 8, 10.0),
        HostServices(identity, frames, Desk()),
    )
    await made.start()
    assert await made.admit(ARTIFACT)
    return made


def model() -> ScriptedModel:
    return ScriptedModel([ModelResponse(content="Done.", finish_reason="stop")])


async def turn(identity: Identity, frames: Frames, actor: Actor = ADA) -> str:
    async with (
        await host(identity, frames) as served,
        agent_runtime(served, frames, model(), agent_settings()) as runtime,
    ):
        client = runtime.client(actor)
        session = (await client.create(spec=AGENT)).id
        return (await (await client.send(session, "hello")).result()).stop_reason


def broken(_: Actor) -> bool:
    raise RuntimeError("fabricated failure")


async def test_somebody_still_admitted_is_asked_about_at_every_gate() -> None:
    identity = Standing(lambda _: True)
    frames = Frames()
    assert await turn(identity, frames) == "final"
    assert identity.asked > 3 and frames.of(REFUSAL) == []


@pytest.mark.parametrize(
    ("answer", "reason"),
    [(lambda _: False, "policy_denied"), (broken, "policy_unavailable")],
    ids=["no longer", "no answer"],
)
async def test_nobody_else_gets_past_a_gate(
    answer: Callable[[Actor], bool], reason: str
) -> None:
    identity, frames = Standing(answer), Frames()
    async with (
        await host(identity, frames) as served,
        agent_runtime(served, frames, ScriptedModel([]), agent_settings()) as runtime,
    ):
        client = runtime.client(ADA)
        doors: list[Callable[[], Awaitable[object]]] = [
            lambda: client.create(spec=AGENT),
            lambda: client.list(),
            lambda: runtime.start_session(ADA, AGENT, {"workspace": ["A"]}),
        ]
        for door in doors:
            with pytest.raises(ExecutionDenied):
                await door()
        with pytest.raises(ExecutionDenied, match=reason):
            await runtime.start_session(ADA, AGENT, {"workspace": ["A"]})
    told = {f[3].split()[0] for f in frames.of(REFUSAL)}
    assert told == ({"person_not_admitted"} if reason == "policy_denied" else set())


async def test_a_batch_actor_is_not_asked_about() -> None:
    identity = Standing(lambda _: False)
    assert await turn(identity, Frames(), Actor("ada", "s1", "batch")) == "final"
    assert identity.asked == 0


async def test_an_identity_service_without_the_answer_is_asked_at_each_call_only() -> (
    None
):
    assert await turn(People(["ada"]), Frames()) == "final"
