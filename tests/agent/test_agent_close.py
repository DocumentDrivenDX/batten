"""CONTRACT-033: `AgentRuntime.aclose` ends the turns, then writes the frames they left."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager

import pytest
from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from batten.contracts import Actor
from batten.tether import AgentCall, AgentRuntime
from tether.client import ModelPort, ModelRequest, ModelResponse, StreamItem
from tether.models.testing import ScriptedModel

ALEX = Actor("alex", "cookie-a")
TURN = "agent:turn:desk-assistant"


class HeldLog(Frames):
    """A log that takes a turn's frames only once `open` is set, and then slowly."""

    def __init__(self) -> None:
        super().__init__()
        self.open = asyncio.Event()

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if operation == TURN:
            await self.open.wait()
            await asyncio.sleep(0.05)
        await super().capture(actor, operation, invocation, status, mutation)


class Endless:
    """A model whose call ends only when it is cancelled."""

    provider = "fabricated-endless"

    def __init__(self) -> None:
        self.running = asyncio.Event()

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        self.running.set()
        await asyncio.Event().wait()
        yield  # ty: ignore[invalid-yield]


async def described(call: AgentCall) -> Mapping[str, object]:
    """With attributes, Tether's frames wait in the background to be written."""
    return {"area": "fabricated"}


@asynccontextmanager
async def opened(log: HeldLog, model: ModelPort) -> AsyncGenerator[AgentRuntime]:
    host = await desk_host(Desk(), log, ["alex"])
    async with agent_runtime(
        host, log, model, agent_settings(), attributes=described
    ) as runtime:
        yield runtime


async def ended_turn(runtime: AgentRuntime) -> None:
    client = runtime.client(ALEX)
    session = await client.create(spec="desk-assistant")
    result = await (await client.send(session.id, "fabricated question")).result()
    assert result.stop_reason == "final"


def scripted() -> ScriptedModel:
    return ScriptedModel([ModelResponse(content="Done.", finish_reason="stop")])


async def test_frames_still_unwritten_at_close_are_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("batten.tether._audit.CLOSE_SECONDS", 0.0)
    log = HeldLog()
    async with opened(log, scripted()) as runtime:
        await ended_turn(runtime)
        with monkeypatch.context() as short:
            short.setattr(runtime._audit, "_seconds", 0.01)
            with pytest.raises(RuntimeError) as late:
                await runtime.aclose()
        assert str(late.value) == "agent frames still being written; the log is in use"
        assert not log.of(TURN)
        log.open.set()


async def test_a_close_writes_the_waiting_frames_of_turns_that_ended() -> None:
    log = HeldLog()
    async with opened(log, scripted()) as runtime:
        await ended_turn(runtime)
        assert not log.of(TURN)
        log.open.set()
        await runtime.aclose()
        assert "stop_reason=final" in log.of(TURN)[-1][3]


async def test_a_close_ends_the_turns_before_it_writes_the_frames() -> None:
    """The frame of a turn's end exists only once the close has ended the turn."""
    log, model = HeldLog(), Endless()
    log.open.set()
    async with opened(log, model) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await client.send(session.id, "fabricated question")
        await model.running.wait()
        await runtime.aclose()
        assert "stop_reason=cancelled" in log.of(TURN)[-1][3]
