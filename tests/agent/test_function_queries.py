"""`query` on what `authorize` and `attributes` are asked about (CONTRACT-033): a query that did
not succeed never ends in an allowed request or a described frame."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.tether import AgentCall, AgentRequest
from test_agent_sessions import ALEX, call, final
from tether.models.testing import ScriptedModel


async def told(desk: Desk, authorize: Callable[[AgentRequest], Awaitable[bool]]) -> str:
    """What the model is told about its `list` call; only its dispatch asks `authorize`."""
    frames, model = Frames(), ScriptedModel([call("list", {}), final()])

    async def dispatch(request: AgentRequest) -> bool:
        return request.action != "dispatch" or await authorize(request)

    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(
        host, frames, model, agent_settings(), authorize=dispatch
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await (await client.send(session.id, "hello")).result()
    return model.requests[1].messages[-1].content


async def test_a_denied_query_the_function_ignores_is_still_a_denial() -> None:
    desk = Desk()

    async def authorize(request: AgentRequest) -> bool:
        assert (await request.query("get", {"id": "none"})).status == "denied"
        return (await request.query("list")).status == "succeeded"

    assert await told(desk, authorize) == "x.batten.policy_unavailable"
    assert [(c.operation, c.actor) for c in desk.calls] == [
        ("get", ALEX),
        ("list", ALEX),
    ]


async def test_a_query_the_function_gives_up_on_is_a_denial() -> None:
    class Slow(Desk):
        async def invoke(self, call: OperationCall) -> OperationOutcome:
            await asyncio.sleep(30)
            return await super().invoke(call)

    async def authorize(request: AgentRequest) -> bool:
        try:
            await asyncio.wait_for(request.query("list"), 0.01)
        except TimeoutError:
            pass
        return True

    assert await told(Slow(), authorize) == "x.batten.policy_unavailable"


async def test_a_request_that_was_kept_cannot_query_later() -> None:
    desk, kept = Desk(), list[AgentRequest]()

    async def authorize(request: AgentRequest) -> bool:
        kept.append(request)
        return (await request.query("list")).status == "succeeded"

    assert "rows" in await told(desk, authorize)
    with pytest.raises(PermissionError, match="query_after_return"):
        await kept[0].query("list")
    assert len(desk.calls) == 2


async def test_attributes_of_many_calls_take_one_place_of_the_host() -> None:
    running, most = 0, 0

    class Counting(Desk):
        async def invoke(self, call: OperationCall) -> OperationOutcome:
            nonlocal running, most
            running, most = running + 1, max(most, running + 1)
            await asyncio.sleep(0.01)
            running -= 1
            return await super().invoke(call)

    async def attributes(call: AgentCall) -> dict[str, object]:
        rows = (await call.query("list")).result["rows"]
        return {"rows": len(rows) if isinstance(rows, list) else -1}

    desk, frames = Counting(), Frames()
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(
        host,
        frames,
        ScriptedModel([final() for _ in range(5)]),
        agent_settings(),
        attributes=attributes,
    ) as runtime:
        client = runtime.client(ALEX)
        sessions = [await client.create(spec="desk-assistant") for _ in range(5)]
        turns = [await client.send(s.id, "hello") for s in sessions]
        for turn in turns:
            assert (await turn.result()).stop_reason == "final"
    assert most == 1 and len(desk.calls) >= 5


async def test_a_value_no_runtime_made_reads_nothing() -> None:
    actor = Actor("alex", "cookie-a")
    for asked in (
        AgentRequest(actor, "dispatch", "list"),
        AgentCall(actor, "helper", "s1", "t1"),
    ):
        with pytest.raises(PermissionError, match="query_unbound"):
            await asked.query("list")
