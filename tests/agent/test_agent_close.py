"""What closing the agents says about audit records that were not written."""

from __future__ import annotations

import asyncio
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
from batten.tether import AgentRuntime
from tether.client import ModelResponse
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


async def one_turn(runtime: AgentRuntime) -> None:
    client = runtime.client(ALEX)
    session = await client.create(spec="desk-assistant")
    await (await client.send(session.id, "What waits?")).result()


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
        with pytest.raises(RuntimeError, match="1 agent audit records were not"):
            await runtime.aclose()
    assert not any("turn_ended" in f[3] for f in frames.items)


async def test_an_audit_write_may_take_longer_than_tethers_own_second() -> None:
    frames = SlowFrames(1.5)
    host = await desk_host(Desk(), frames, ["alex"])
    model = ScriptedModel([ModelResponse(content="Done.", finish_reason="stop")])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        await one_turn(runtime)
    assert "turn_ended" in frames.of("agent:turn:desk-assistant")[-1][3]
