"""What closing the agents says about audit records that were not written."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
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
from tether.client import ClientHost, DeliveryStats, ModelResponse
from tether.models.testing import ScriptedModel

ALEX = Actor("alex", "cookie-a")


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


async def one_turn(runtime: AgentRuntime) -> None:
    client = runtime.client(ALEX)
    session = await client.create(spec="desk-assistant")
    result = await (await client.send(session.id, "What waits?")).result()
    assert result.stop_reason == "final"


async def test_a_close_says_once_that_audit_records_were_lost() -> None:
    """The resources are free by then, so a later close lets the caller's cleanup go on."""
    frames, config = SlowFrames(3600), binding()
    limits = config.client_limits.model_copy(update={"shutdown_timeout_seconds": 1})
    config = replace(config, client_limits=limits)
    host = await desk_host(Desk(), frames, ["alex"])
    model = ScriptedModel([ModelResponse(content="Done.", finish_reason="stop")])
    async with agent_runtime(
        host, frames, model, agent_settings(), config=config
    ) as runtime:
        await one_turn(runtime)
        with pytest.raises(RuntimeError, match="lost: undelivered=1 .* failed=1$"):
            await runtime.aclose()
    assert not any("turn_ended" in f[3] for f in frames.items)


async def test_a_record_the_host_refused_fails_no_call_so_the_close_says_it() -> None:
    frames = RefusingFrames()
    host = await desk_host(Desk(), frames, ["alex"])
    model = ScriptedModel([ModelResponse(content="Done.", finish_reason="stop")])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        await one_turn(runtime)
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
    model = ScriptedModel([ModelResponse(content="Done.", finish_reason="stop")])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        await one_turn(runtime)
    assert "turn_ended" in frames.of("agent:turn:desk-assistant")[-1][3]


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


async def area(_asked: AgentCall) -> Mapping[str, object]:
    return {"area": "A-1"}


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
        host, frames, model, agent_settings(), config=config, attributes=area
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
    assert "stop_reason=cancelled" in frames.of("agent:turn:desk-assistant")[-1][3]
