"""CONTRACT-033: `AgentRuntime.aclose` ends the turns, then writes the frames they left, and
raises one error that names everything that went wrong."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from agent_support import (
    Desk,
    Frames,
    agent_runtime,
    agent_settings,
    binding,
    desk_host,
)
from batten.contracts import Actor
from batten.tether import AgentCall, AgentRuntime, _audit
from batten.tether._runtime import LOST
from test_agent_sessions import Stubborn
from tether.client import (
    ClientHost,
    DeliveryStats,
    ModelPort,
    ModelRequest,
    ModelResponse,
    StreamItem,
)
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


class SlowFrames(Frames):
    """Observations that take `seconds` to write the record of a turn's end."""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.seconds = seconds

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if status.startswith("turn_ended"):
            await asyncio.sleep(self.seconds)
        await super().capture(actor, operation, invocation, status, mutation)


class RefusingFrames(Frames):
    """Observations that refuse the record of a turn's end."""

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if status.startswith("turn_ended"):
            raise RuntimeError("required capture unavailable")
        await super().capture(actor, operation, invocation, status, mutation)


async def test_a_close_says_once_that_audit_records_were_lost() -> None:
    """The resources are free by then, so a later close lets the caller's cleanup go on."""
    frames, config = SlowFrames(3600), binding()
    limits = config.client_limits.model_copy(update={"shutdown_timeout_seconds": 1})
    config = replace(config, client_limits=limits)
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(
        host, frames, scripted(), agent_settings(), config=config
    ) as runtime:
        await ended_turn(runtime)
        # The write and the close run out of time about a millisecond apart. The records that
        # wait behind the write are lost too when the machine is busy just then.
        reports: list[str] = []
        for _ in range(3):
            try:
                await runtime.aclose()
            except RuntimeError as error:
                reports.append(str(error))
        (report,) = reports  # the first close says it, and no later one does
        assert re.search(r"lost: undelivered=[1-9]\d* .* failed=1$", report)
    assert not any("turn_ended" in f[3] for f in frames.items)


async def test_a_record_the_host_refused_fails_no_call_so_the_close_says_it() -> None:
    frames = RefusingFrames()
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(host, frames, scripted(), agent_settings()) as runtime:
        await ended_turn(runtime)
        with pytest.raises(RuntimeError, match="lost: undelivered=0 .* failed=1$"):
            await runtime.aclose()


@pytest.mark.parametrize("name", LOST)
async def test_every_way_a_record_is_lost_is_counted(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when Tether says that it closed, which it does unless records were undelivered."""
    stats = DeliveryStats.model_validate({name: 2})
    monkeypatch.setattr(ClientHost, "audit_stats", property(lambda _host: stats))
    frames, model = Frames(), ScriptedModel([])
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        with pytest.raises(RuntimeError, match=f"lost: .*{name}=2"):
            await runtime.aclose()


async def test_an_audit_write_may_take_longer_than_tethers_own_second() -> None:
    frames = SlowFrames(1.5)
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(host, frames, scripted(), agent_settings()) as runtime:
        await ended_turn(runtime)
    assert "turn_ended" in frames.of(TURN)[-1][3]


class HeldFrames(Frames):
    """A log that refuses its first agent frame and holds the second until `release`."""

    def __init__(self) -> None:
        super().__init__()
        self.held, self.release, self.seen = asyncio.Event(), asyncio.Event(), 0

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if operation.startswith("agent:") and status != "session_started":
            self.seen += 1
            if self.seen == 1:
                raise OSError("fabricated refusal")
            if self.seen == 2:
                self.held.set()
                await self.release.wait()
        await super().capture(actor, operation, invocation, status, mutation)


async def test_one_error_names_everything_that_went_wrong(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn that does not end, a frame still being written and a frame that was refused.
    With `attributes`, frames are written in the background, where Tether sees no refusal."""
    monkeypatch.setattr(_audit, "CLOSE_SECONDS", 0.0)
    frames, model, config = HeldFrames(), Stubborn(), binding()
    limits = config.client_limits.model_copy(update={"shutdown_timeout_seconds": 0.01})
    config = replace(
        config,
        client_limits=limits,
        settle_timeout_seconds=0.01,
        fact_timeout_seconds=0.1,
    )
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(
        host, frames, model, agent_settings(), config=config, attributes=described
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await client.send(session.id, "What waits?")
        await model.running.wait()
        await frames.held.wait()
        with pytest.raises(RuntimeError) as raised:
            await runtime.aclose()
        message = str(raised.value)
        assert "agent turns still ending" in message
        assert "agent frames still being written" in message
        assert "agent audit records were lost: " in message and "failed=1" in message
        model.release.set()
        frames.release.set()
        runtime._settle = 60
        monkeypatch.setattr(_audit, "CLOSE_SECONDS", 60.0)
        await runtime.aclose()  # everything has ended, and the loss was already raised
    assert "stop_reason=cancelled" in frames.of(TURN)[-1][3]
