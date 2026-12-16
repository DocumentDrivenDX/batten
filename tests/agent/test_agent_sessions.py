"""SD-010 slice 3 (unit): CONTRACT-033 conformance on the desk double, in-memory store."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace

import pytest
from agent_support import (
    Desk,
    Frames,
    agent_runtime,
    agent_settings,
    binding,
    desk_host,
    unhurried,
)
from approval_desk.agent import SETTINGS
from batten.contracts import Actor
from batten.tether import AgentRequest, FactContext
from pydantic import JsonValue
from tether.client import (
    Answer,
    ExecutionDenied,
    ModelRequest,
    ModelResponse,
    StreamItem,
    TokenUsage,
    ToolCall,
)
from tether.models.testing import ScriptedModel

ALEX, SAM = Actor("alex", "cookie-a"), Actor("sam", "cookie-s")
SECRET = "fabricated private question marker"


def call(
    name: str, arguments: dict[str, JsonValue], ident: str = "c1"
) -> ModelResponse:
    return ModelResponse(
        tool_calls=(ToolCall(id=ident, name=name, arguments=arguments),),
        finish_reason="tool_calls",
    )


def final(text: str = "Done.") -> ModelResponse:
    return ModelResponse(content=text, finish_reason="stop")


def offered(model: ScriptedModel, step: int) -> set[str]:
    return {t.name for t in model.requests[step].tools}


async def test_a_turn_lists_reads_and_answers_final() -> None:
    desk, frames = Desk(), Frames()
    row = desk.add("sam", "Fabricated desk lamp")
    model = ScriptedModel([
        call("list", {}),
        call("get", {"id": row["id"]}, "c2"),
        final(),
    ])
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, SECRET)).result()
        assert result.stop_reason == "final"
        entries = await client.entries(session.id)
        assert entries.items
    assert [c.operation for c in desk.calls] == ["list", "get"]


async def test_a_looping_script_stops_at_max_steps() -> None:
    desk, frames = Desk(), Frames()
    model = ScriptedModel([call("list", {}, f"c{i}") for i in range(4)])
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(
        host, frames, model, agent_settings(max_steps=2)
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, "loop")).result()
    assert result.stop_reason == "step_limit"
    assert len(desk.calls) == 2


async def run(
    script: list[ModelResponse],
    *,
    guard: Callable[[str], Awaitable[bool]] | None = None,
    authorize: Callable[[AgentRequest], Awaitable[bool]] | None = None,
    settings: dict[str, object] | None = None,
    actor: Actor = ALEX,
) -> tuple[str, ScriptedModel, Desk, Frames]:
    desk, frames = Desk(), Frames()
    model = ScriptedModel(script)
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(
        host,
        frames,
        model,
        settings or agent_settings(),
        guard=guard,
        authorize=authorize,
    ) as runtime:
        client = runtime.client(
            actor, roles=frozenset({"reviewers"}) if actor is SAM else frozenset()
        )
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, SECRET)).result()
    return result.stop_reason, model, desk, frames


def denying(*refused: str) -> Callable[[str], Awaitable[bool]]:
    async def guard(operation: str) -> bool:
        return operation not in refused

    return guard


async def test_the_ledger_refuses_the_alias_the_agent_and_a_tool() -> None:
    stop, model, _, frames = await run(
        [final()], guard=denying("model:stream:assistant")
    )
    assert stop != "final" and model.requests == []
    stop, model, _, frames = await run(
        [final()], guard=denying("agent:session:desk-assistant")
    )
    assert stop != "final" and model.requests == []
    assert (
        "alex",
        "agent:refusal:desk-assistant",
        frames.items[-1][2],
        "permission_unbound",
        False,
    ) in frames.items
    stop, model, desk, frames = await run(
        [call("list", {}), final()], guard=denying("agent:tool:desk-assistant:list")
    )
    assert desk.calls == []
    assert model.requests[1].messages[-1].content == "x.batten.permission_unbound"


async def test_roles_and_the_application_hook_refuse() -> None:
    stop, model, _, _ = await run(
        [final()], settings=agent_settings(roles=["reviewers"])
    )
    assert stop != "final" and model.requests == []
    stop, _, _, _ = await run(
        [final()], settings=agent_settings(roles=["reviewers"]), actor=SAM
    )
    assert stop == "final"

    seen: list[AgentRequest] = []

    async def authorize(request: AgentRequest) -> bool:
        seen.append(request)
        return request.action != "dispatch"

    stop, model, desk, _ = await run([call("list", {}), final()], authorize=authorize)
    assert desk.calls == []
    assert model.requests[1].messages[-1].content == "x.batten.denied"
    dispatch = next(r for r in seen if r.action == "dispatch")
    assert (dispatch.agent, dispatch.operation, dispatch.arguments) == (
        "desk-assistant",
        "list",
        {},
    )

    async def broken(request: AgentRequest) -> bool:
        raise RuntimeError("fabricated failure")

    with pytest.raises(ExecutionDenied, match="policy_denied"):
        await run([final()], authorize=broken)


async def approval_turn(answer: bool) -> tuple[str, Desk]:
    desk, frames = Desk(), Frames()
    row = desk.add("sam", "Fabricated phone request")
    arguments: dict[str, JsonValue] = {
        "id": row["id"],
        "revision": row["revision"],
        "decision": "approved",
    }
    model = ScriptedModel([call("decide", arguments), final("Decided.")])
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(
        host, frames, model, agent_settings(approval="manual")
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        waiting = await (await client.send(session.id, "Approve it")).result()
        assert waiting.pending and desk.calls == []
        handle = await client.confirm(
            session.id, waiting.pending[0].invocation_id, Answer(approved=answer)
        )
        assert handle is not None
        done = await handle.result()
    return done.stop_reason, desk


async def test_manual_decide_waits_then_approve_continues_and_decline_declines() -> (
    None
):
    stop, desk = await approval_turn(True)
    assert stop == "final" and desk.changes == 1
    stop, desk = await approval_turn(False)
    assert desk.changes == 0
    assert desk.calls == []


async def test_states_gate_decide_and_return_to_review() -> None:
    """CONTRACT-033 conformance 5, the SD-010 section 3 test."""
    desk, frames = Desk(), Frames()
    row_holder: dict[str, str] = {}

    def decide() -> ModelResponse:
        row = desk.rows[row_holder["id"]]
        arguments: dict[str, JsonValue] = {
            "id": row["id"],
            "revision": row["revision"],
            "decision": "approved",
        }
        return call("decide", arguments, "c9")

    model = ScriptedModel([
        call("decide", {"id": "x", "revision": "y", "decision": "approved"}),
        final("Nothing waits."),
    ])
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(host, frames, model, SETTINGS) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        first = await (await client.send(session.id, "Decide something")).result()
        # 1. No pending request: decide is not offered. Tether refuses a response that
        #    names a tool it was not offered, so nothing is invoked.
        assert offered(model, 0) == {"list", "get"}
        assert (first.stop_reason, first.reason) == (
            "model_unavailable",
            "invalid_response",
        )
        assert desk.calls == [c for c in desk.calls if c.operation == "list"]
        first_prompt = model.requests[0].system

        # 2. Another person submits a request; the next step offers decide and the
        #    prompt section changes.
        row_holder["id"] = desk.add("sam", "Fabricated keyboard request")["id"]
        model._script = (decide(), final("Approved."), final("Back to review."))
        model._position = 0
        waiting = await (await client.send(session.id, "What now?")).result()
        assert offered(model, 1) == {"list", "get", "decide"}
        assert model.requests[1].system != first_prompt
        assert "awaits this reviewer" in model.requests[1].system

        # 3. The reviewer approves the scripted decide; the row changes once.
        handle = await client.confirm(
            session.id, waiting.pending[0].invocation_id, Answer(approved=True)
        )
        assert handle is not None
        await handle.result()
        assert desk.changes == 1
        assert desk.rows[row_holder["id"]]["state"] == "approved"

        # 4. awaiting_me is false again: back in review.
        await (await client.send(session.id, "And now?")).result()
        assert offered(model, len(model.requests) - 1) == {"list", "get"}

    # 5. Both state changes are audited, without text.
    changes = [f[3] for f in frames.items if f[1] == "agent:state:desk-assistant"]
    assert changes == [
        "state_entered state=review",
        "state_entered state=decide",
        "state_entered state=review",
    ]
    assert SECRET not in json.dumps(frames.items)


async def test_a_state_that_changes_before_dispatch_refuses_the_call() -> None:
    """Facts are recomputed before dispatch: offered at the step, gone at the call."""
    desk, frames = Desk(), Frames()
    answers = iter([True, False])

    async def flipping(context: FactContext) -> bool:
        return next(answers, False)

    arguments: dict[str, JsonValue] = {
        "id": "x",
        "revision": "y",
        "decision": "approved",
    }
    model = ScriptedModel([call("decide", arguments), final()])
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(
        host, frames, model, SETTINGS, facts={"awaiting_me": flipping}
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await (await client.send(session.id, "Decide")).result()
    assert offered(model, 0) == {"list", "get", "decide"}
    assert model.requests[1].messages[-1].content == "x.batten.state_tool_not_offered"
    assert desk.calls == []
    assert any(f[3] == "state_tool_not_offered tool=decide" for f in frames.items)


async def test_a_failing_fact_ends_the_step_and_offers_no_tool() -> None:
    desk, frames = Desk(), Frames()
    model = ScriptedModel([final()])

    async def broken(context: FactContext) -> bool:
        raise RuntimeError("fabricated failure")

    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(
        host, frames, model, SETTINGS, facts={"awaiting_me": broken}
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, "hello")).result()
    assert result.stop_reason != "final"
    assert model.requests == [] and desk.calls == []
    assert any(
        f[3] == "state_unavailable fact=awaiting_me cause=fact_error"
        for f in frames.items
    )


async def test_audit_frames_carry_no_message_argument_or_result_text() -> None:
    desk, frames = Desk(), Frames()
    row = desk.add("sam", "Fabricated private title marker")
    model = ScriptedModel([
        call("get", {"id": row["id"]}),
        final("fabricated reply marker"),
    ])
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await (await client.send(session.id, SECRET)).result()
    text = json.dumps(frames.items)
    assert {f[1].rsplit(":", 1)[0] for f in frames.items} >= {
        "agent:turn",
        "agent:model_call",
        "model:stream",
    }
    for marker in (
        SECRET,
        "Fabricated private title marker",
        "fabricated reply marker",
        row["id"],
    ):
        assert marker not in text


async def test_another_person_asking_about_a_session_does_not_stand_in_for_its_owner() -> (
    None
):
    desk, frames = Desk(), Frames()
    model = ScriptedModel([final(), final("Still mine.")])
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(host, frames, model, SETTINGS) as runtime:
        owner = runtime.client(ALEX)
        session = await owner.create(spec="desk-assistant")
        await (await owner.send(session.id, "hello")).result()
        with pytest.raises(Exception):  # Tether: not found for anyone but the owner
            await runtime.client(SAM).get(session.id)
        again = await (await owner.send(session.id, "again")).result()
    assert again.stop_reason == "final"
    lists = [c for c in desk.calls if c.operation == "list"]
    assert lists and all(c.actor == ALEX for c in lists)


async def test_audit_correlates_the_model_call_and_its_token_counts() -> None:
    desk, frames = Desk(), Frames()
    model = ScriptedModel([
        ModelResponse(
            content="Done.",
            finish_reason="stop",
            usage=TokenUsage(input_tokens=13, output_tokens=5),
        )
    ])
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(host, frames, model, agent_settings()) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, "hello")).result()
    started, stream = [f for f in frames.items if f[1] == "model:stream:assistant"]
    assert (started[2], started[3]) == (stream[2], "started")
    assert stream[3] == "ok in=13 out=5"
    (call,) = [f for f in frames.items if f[1] == "agent:model_call:desk-assistant"]
    assert f"model_call_id={stream[2]}" in call[3]
    assert "in=13 out=5" in call[3]
    assert f"source_turn_id={result.turn_id}" in call[3]
    (ended,) = [
        f
        for f in frames.items
        if f[1] == "agent:turn:desk-assistant" and f[3].startswith("turn_ended")
    ]
    assert "stop_reason=final" in ended[3]


def test_an_agent_provider_refuses_to_run_without_a_guard() -> None:
    from batten.agent import parse_agents
    from batten.tether import BattenProvider

    with pytest.raises(ValueError, match="guard"):
        BattenProvider(parse_agents(agent_settings()))


async def test_the_runtime_caps_requests_at_the_declared_alias() -> None:
    desk, frames = Desk(), Frames()
    model = ScriptedModel([final()])
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(host, frames, model, agent_settings(), cap=16) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await (await client.send(session.id, "hello")).result()
    assert model.requests[0].max_output_tokens == 16


async def test_a_fact_that_runs_out_of_time_is_audited_as_a_timeout() -> None:
    from batten.agent import parse_agents
    from batten.tether import StateUnavailable
    from batten.tether._states import States

    async def stalled(context: FactContext) -> bool:
        await asyncio.Event().wait()
        return True

    async def own_timeout(context: FactContext) -> bool:
        raise TimeoutError

    host = await desk_host(Desk(), Frames(), ["alex"])
    (agent,) = parse_agents(SETTINGS)
    for fact, cause in ((stalled, "fact_timeout"), (own_timeout, "fact_error")):
        states = States(host, (), {"awaiting_me": fact}, 0.01)
        with pytest.raises(StateUnavailable) as refused:
            await states.resolve(agent, ALEX, "s", {})
        assert (
            refused.value.audit == f"state_unavailable fact=awaiting_me cause={cause}"
        )


class Stubborn:
    """A model whose call, once cancelled, ends only when the test lets it."""

    provider = "fabricated-stubborn"

    def __init__(self) -> None:
        self.running, self.release = asyncio.Event(), asyncio.Event()

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        self.running.set()
        try:
            await asyncio.Event().wait()
        finally:
            await unhurried(self.release.wait())
        yield  # ty: ignore[invalid-yield]


async def test_a_close_says_when_a_turn_has_not_ended_and_waits_again() -> None:
    frames, model, config = Frames(), Stubborn(), binding()
    limits = config.client_limits.model_copy(update={"shutdown_timeout_seconds": 0.01})
    config = replace(config, client_limits=limits, settle_timeout_seconds=0.01)
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(
        host, frames, model, agent_settings(), config=config
    ) as runtime:
        client = runtime.client(ALEX)
        session = await client.create(spec="desk-assistant")
        await client.send(session.id, SECRET)
        await model.running.wait()
        with pytest.raises(RuntimeError, match="still ending"):
            await runtime.aclose()
        model.release.set()
        runtime._settle = 60
        await runtime.aclose()
        ended = frames.of("agent:turn:desk-assistant")[-1]
        assert "stop_reason=cancelled" in ended[3]
