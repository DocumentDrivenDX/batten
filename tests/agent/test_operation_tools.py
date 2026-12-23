"""SD-010 slice 2: declared operations as Tether tools (CONTRACT-032 conformance 1-5)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

import pytest
from agent_support import (
    ARTIFACT,
    OPERATIONS,
    TOOLS,
    Desk,
    Frames,
    agent_settings,
    client_host,
    desk_host,
)
from batten.agent import AgentError, check_agents, parse_agents
from batten.contracts import Actor, OperationCall, OperationOutcome, audit_facts
from batten.tether import (
    OperationTool,
    OutcomeUncertain,
    SessionRef,
    operation_tools,
    result_text,
    tether_actor,
    tool_key,
)
from pydantic import JsonValue
from tether.client import Actor as TetherActor
from tether.client import AgentSpec, ModelResponse, ToolCall, ToolContext, TurnResult
from tether.models.testing import ScriptedModel


async def retrieve(resource: str, fetch: Callable[[], object]) -> object:
    return fetch()


def spec(tools: tuple[str, ...] = ("list", "get", "decide")) -> AgentSpec:
    return AgentSpec(
        id="desk-assistant",
        version="0.1.0",
        title="Approval desk assistant",
        instructions="Help with fabricated requests.",
        model="assistant",
        tools=tools,
    )


def call(
    name: str, arguments: dict[str, JsonValue], ident: str = "c1"
) -> ModelResponse:
    return ModelResponse(
        tool_calls=(ToolCall(id=ident, name=name, arguments=arguments),),
        finish_reason="tool_calls",
    )


def final(text: str = "Done.") -> ModelResponse:
    return ModelResponse(content=text, finish_reason="stop")


async def tools_for(desk: Desk, frames: Frames) -> tuple[OperationTool, ...]:
    host = await desk_host(desk, frames, ["alex", "sam"])
    agents = parse_agents(agent_settings())
    return operation_tools(agents, OPERATIONS, host, ARTIFACT.id)


async def test_definitions_equal_the_declaration_entries() -> None:
    tools = {t.name: t for t in await tools_for(Desk(), Frames())}
    assert set(tools) == {"list", "get", "decide"}
    assert tools["list"].effect == tools["get"].effect == "read_only"
    assert tools["decide"].effect == "effectful" and tools["decide"].always_ask
    for entry in TOOLS:
        tool = tools[str(entry["operation"])]
        assert tool.description == entry["description"]
        assert tool.input_model.model_json_schema() == entry["schema"]


def test_admission_refuses_unknown_or_undescribed_operations() -> None:
    with pytest.raises(AgentError, match="invalid_declaration"):
        check_agents(
            parse_agents(agent_settings(tools=[{**TOOLS[0], "operation": "x"}])),
            OPERATIONS,
            {"assistant"},
        )
    with pytest.raises(AgentError, match="invalid_declaration"):
        parse_agents(
            agent_settings(tools=[{"operation": "list", "schema": {"type": "object"}}])
        )
    with pytest.raises(AgentError, match="invalid_declaration"):
        parse_agents(agent_settings(tools=[{"operation": "list", "description": "x"}]))
    host_input = {"type": "object", "properties": {"actor": {"type": "string"}}}
    with pytest.raises(AgentError, match="invalid_declaration"):
        parse_agents(agent_settings(tools=[{**TOOLS[0], "schema": host_input}]))
    with pytest.raises(AgentError, match="invalid_declaration"):
        check_agents(parse_agents(agent_settings()), OPERATIONS, {"other"})


async def turn(
    desk: Desk, frames: Frames, script: list[ModelResponse], subject: str = "alex"
) -> tuple[TurnResult, ScriptedModel]:
    host = await desk_host(desk, frames, ["alex", "sam"])
    tools = operation_tools(
        parse_agents(agent_settings()), OPERATIONS, host, ARTIFACT.id
    )
    model = ScriptedModel(script)
    async with client_host(model, [spec()], tools) as tether:
        client = tether.client(tether_actor(Actor(subject, "cookie")))
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, "What is waiting?")).result()
        return result, model


async def test_a_turn_lists_and_reads_through_host_invoke() -> None:
    desk, frames = Desk(), Frames()
    row = desk.add("sam", "Fabricated laptop request")
    result, model = await turn(
        desk, frames, [call("list", {}), call("get", {"id": row["id"]}, "c2"), final()]
    )
    assert result.stop_reason == "final"
    assert [c.operation for c in desk.calls] == ["list", "get"]
    assert all(c.actor == Actor("alex", "cookie") for c in desk.calls)
    assert all(c.key is None for c in desk.calls)  # reads carry no command key
    offered = model.requests[0].tools
    assert {t.name for t in offered} == {"list", "get", "decide"}
    seen = model.requests[1].messages[-1].content
    assert json.loads(seen)["rows"][0]["title"] == "Fabricated laptop request"


async def test_invalid_arguments_produce_a_typed_error_and_no_invoke() -> None:
    desk, frames = Desk(), Frames()
    _, model = await turn(desk, frames, [call("get", {"id": 7}), final()])
    assert desk.calls == []
    assert frames.of("get") == []
    seen = model.requests[1].messages[-1]
    assert seen.is_error and seen.content == "invalid_arguments"


async def test_a_host_denial_reaches_the_model_typed_with_one_refusal_frame() -> None:
    desk, frames = Desk(), Frames()
    row = desk.add("sam", "Fabricated hidden request")
    desk.hidden.add(row["id"])
    _, model = await turn(desk, frames, [call("get", {"id": row["id"]}), final()])
    seen = model.requests[1].messages[-1].content
    assert seen == "denied: DENIED"
    assert "Fabricated hidden request" not in seen
    statuses = [f[3] for f in frames.of("get")]
    assert statuses == ["started", "denied"]


async def test_a_rerun_with_the_same_invocation_sends_the_same_key_and_changes_once() -> (
    None
):
    desk, frames = Desk(), Frames()
    row = desk.add("sam", "Fabricated travel request")
    tools = {t.name: t for t in await tools_for(desk, frames)}
    decide = tools["decide"]
    context = ToolContext(
        actor=tether_actor(Actor("alex", "cookie")),
        invocation_id="fabricated-invocation",
        capabilities={SessionRef: SessionRef("session-1")},
        retrieve=retrieve,
    )
    args = decide.input_model.model_validate({
        "id": row["id"],
        "revision": row["revision"],
        "decision": "approved",
    })
    first = await decide.run(context, args)
    second = await decide.run(context, args)
    assert first == second
    assert desk.calls[0].key == desk.calls[1].key
    assert desk.changes == 1 and desk.rows[row["id"]]["state"] == "approved"


async def test_a_tool_without_a_host_actor_never_invokes() -> None:
    desk, frames = Desk(), Frames()
    tools = {t.name: t for t in await tools_for(desk, frames)}
    context = ToolContext(
        actor=TetherActor(id="alex"),
        invocation_id="i",
        capabilities={SessionRef: SessionRef("s")},
        retrieve=retrieve,
    )
    args = tools["list"].input_model.model_validate({})
    assert await tools["list"].run(context, args) == "denied: unauthenticated"
    assert desk.calls == []


class ObservedDesk(Desk):
    """Keeps the surface the audit facts name while each call runs."""

    def __init__(self) -> None:
        super().__init__()
        self.surfaces: list[str | None] = []

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        facts = audit_facts()
        self.surfaces.append(facts.via if facts else None)
        return await super().invoke(call)


async def test_a_tool_call_is_marked_as_coming_through_tether() -> None:
    desk = ObservedDesk()
    tools = {t.name: t for t in await tools_for(desk, Frames())}
    context = ToolContext(
        actor=tether_actor(Actor("alex", "cookie")),
        invocation_id="i",
        capabilities={SessionRef: SessionRef("s")},
        retrieve=retrieve,
    )
    await tools["list"].run(context, tools["list"].input_model.model_validate({}))
    assert desk.surfaces == ["tether"]
    assert audit_facts() is None


def test_keys_are_uuid_hex_and_deterministic() -> None:
    key = tool_key("approval-desk", "session-1", "invocation-1")
    assert re.fullmatch(r"[a-f0-9-]{32,36}", key)
    assert key == tool_key("approval-desk", "session-1", "invocation-1")
    assert key != tool_key("approval-desk", "session-2", "invocation-1")


def test_outcomes_map_to_typed_results() -> None:
    assert (
        result_text(OperationOutcome("denied", "k", {}, "DENIED"), False)
        == "denied: DENIED"
    )
    assert (
        result_text(OperationOutcome("not_found", "k", {}, None), False)
        == "not_found: not_found"
    )
    assert (
        result_text(OperationOutcome("unavailable", "k", {}, "timeout"), False)
        == "unavailable"
    )
    assert (
        result_text(OperationOutcome("uncertain", "k", {}, "timeout"), False)
        == "uncertain"
    )
    with pytest.raises(OutcomeUncertain):
        result_text(OperationOutcome("uncertain", "k", {}, "timeout"), True)


async def test_declared_grants_allow_exactly_the_declared_names() -> None:
    from batten.model import AliasSpec
    from batten.tether import declared_grants

    guard = declared_grants(parse_agents(agent_settings()), [AliasSpec("assistant")])
    assert await guard("model:stream:assistant")
    assert await guard("agent:session:desk-assistant")
    assert await guard("agent:tool:desk-assistant:decide")
    assert not await guard("agent:tool:desk-assistant:submit")
    assert not await guard("model:stream:other")
    assert not await guard("agent:session:other")
