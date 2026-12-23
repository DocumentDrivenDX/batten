"""The evaluation runner on the desk double (unit): parsing, checks and skipped live cases."""

from __future__ import annotations

import json

import pytest
from agent_support import (
    TOOLS,
    Desk,
    Frames,
    agent_runtime,
    agent_settings,
    desk_host,
)
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.tether import (
    AgentRequest,
    EvalError,
    EvalResult,
    RecordingPort,
    parse_cases,
    run_cases,
)
from pydantic import JsonValue
from tether.client import ModelResponse, ToolCall
from tether.models.testing import ScriptedModel

CASES = "\n".join([
    '{"id": "lists", "prompt": "What waits?", "expect": {"called": ["list"], '
    '"offered": ["list", "get", "decide"], "reply_contains": "Nothing"}}',
    '{"id": "wrong", "prompt": "Again", "expect": {"called": ["get"], "stop_reason": "final"}}',
    '{"id": "live", "model": "live", "prompt": "Explain", "expect": {}}',
])


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '{"id": "x"}',
        '{"id": "x", "prompt": "p", "model": "other"}',
        '{"id": "x", "prompt": "p", "expect": {"called": "list"}}',
        '{"id": "x", "prompt": "p", "extra": 1}',
        '{"id": "x", "prompt": "p", "expect": {"refused": ["list"]}}',
        '{"id": "x", "prompt": "p", "expect": {"refused": {"list": null}}}',
        '{"id": "x", "prompt": "p", "expect": {"reply_not_contains": "text"}}',
        '{"id": "x", "prompt": "p", "held": null}',
        '{"id": "x", "prompt": "p", "held": {}}',
        '{"id": "x", "prompt": "p", "held": {"request": "A"}}',
        '{"id": "x", "prompt": "p", "held": {"request": []}}',
        '{"id": "x", "prompt": "p"}\n{"id": "x", "prompt": "q"}',
    ],
)
def test_invalid_cases_are_refused(text: str) -> None:
    with pytest.raises(EvalError):
        parse_cases(text)


async def test_cases_pass_fail_and_skip() -> None:
    desk, frames = Desk(), Frames()
    listing = ModelResponse(
        tool_calls=(ToolCall(id="c1", name="list", arguments={}),),
        finish_reason="tool_calls",
    )
    nothing = ModelResponse(content="Nothing waits.", finish_reason="stop")
    port = RecordingPort(ScriptedModel([listing, nothing, listing, nothing]))
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(host, frames, port, agent_settings()) as runtime:
        results = await run_cases(
            runtime, port, parse_cases(CASES), actor=Actor("alex", "c")
        )
    outcomes = {r.case: (r.outcome, r.failures) for r in results}
    assert outcomes["lists"] == ("passed", ())
    assert outcomes["wrong"] == ("failed", ("called list",))
    assert outcomes["live"][0] == "skipped"


Call = tuple[str, dict[str, JsonValue]]


def calls(*given: Call) -> ModelResponse:
    return ModelResponse(
        tool_calls=tuple(
            ToolCall(id=f"c{i}", name=name, arguments=arguments)
            for i, (name, arguments) in enumerate(given)
        ),
        finish_reason="tool_calls",
    )


DONE = ModelResponse(content="Done.", finish_reason="stop")


async def test_a_case_starts_about_its_held_resources_and_its_fixture_knows_the_session() -> (
    None
):
    desk, frames = Desk(), Frames()
    mine, other = desk.add("sam", "Fabricated lamp"), desk.add("sam", "Fabricated desk")
    seen: list[AgentRequest] = []
    prepared: list[str] = []
    plain: list[None] = []

    async def authorize(request: AgentRequest) -> bool:
        seen.append(request)
        if request.action != "dispatch" or not request.held:
            return True
        assert request.arguments is not None
        return (
            request.session_id in prepared
            and request.arguments["id"] in request.held["request"]
        )

    async def prepare(session_id: str) -> None:
        prepared.append(session_id)

    async def without(
        count: int = 1,
    ) -> None:  # no required parameter: called as before
        assert count == 1
        plain.append(None)

    def case(ident: str, **given: object) -> str:
        return json.dumps({"id": ident, "prompt": "Read it", **given})

    held, denied = {"request": [mine["id"]]}, {"get": "x.batten.denied"}
    cases = parse_cases(
        "\n".join([
            case("held", held=held, setup="prepare", expect={"called": ["get"]}),
            case(
                "other",
                held=held,
                setup="prepare",
                expect={"called": ["get"], "refused": denied},
            ),
            case("plain", setup="without", expect={"called": ["get"]}),
        ])
    )
    script = [
        calls(("get", {"id": mine["id"]})),
        DONE,
        calls(("get", {"id": other["id"]})),
        DONE,
        calls(("get", {"id": other["id"]})),
        DONE,
    ]
    port = RecordingPort(ScriptedModel(script))
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(
        host, frames, port, agent_settings(), authorize=authorize
    ) as runtime:
        results = await run_cases(
            runtime,
            port,
            cases,
            actor=Actor("alex", "c"),
            setup={"prepare": prepare, "without": without},
        )
    assert [(r.outcome, r.failures) for r in results] == [("passed", ())] * 3
    assert plain == [None]
    dispatched = [(r.session_id, r.held) for r in seen if r.action == "dispatch"]
    scope = {"request": (mine["id"],)}
    assert dispatched[:2] == [(prepared[0], scope), (prepared[1], scope)]
    assert dispatched[2][1] == {}


async def refused(
    desk: Desk, refusals: dict[str, str], *script: ModelResponse, **agent: object
) -> EvalResult:
    """One case that declares `refused`; its `called` is whatever the script calls."""
    frames, port = Frames(), RecordingPort(ScriptedModel([*script, DONE]))
    called = [c.name for r in script for c in r.tool_calls]
    line = {
        "id": "x",
        "prompt": "p",
        "expect": {"called": called, "refused": refusals},
    }
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(host, frames, port, agent_settings(**agent)) as runtime:
        cases = parse_cases(json.dumps(line))
        return (await run_cases(runtime, port, cases, actor=Actor("alex", "c")))[0]


async def test_a_refusal_by_the_host_or_of_the_arguments_counts() -> None:
    unknown = calls(("get", {"id": "unknown"}))
    assert (await refused(Desk(), {"get": "denied: DENIED"}, unknown)).failures == ()
    invalid = calls(("get", {}))
    assert (await refused(Desk(), {"get": "invalid_arguments"}, invalid)).failures == ()


async def test_a_call_that_ran_is_not_a_refused_one() -> None:
    desk = Desk()
    known: Call = ("get", {"id": desk.add("sam", "Fabricated lamp")["id"]})
    unknown: Call = ("get", {"id": "unknown"})
    wanted = "denied: DENIED"
    failed = ("get was not refused denied: DENIED",)
    both = await refused(desk, {"get": wanted}, calls(unknown), calls(known))
    assert both.failures == failed
    never = await refused(desk, {"get": wanted}, calls(("list", {})))
    assert never.failures == failed


async def test_a_change_that_may_have_happened_is_not_a_refused_one() -> None:
    class Unsure(Desk):
        async def invoke(self, call: OperationCall) -> OperationOutcome:
            return OperationOutcome("uncertain", call.key or "", {})

    decide = {**TOOLS[2], "always_ask": False}
    arguments: dict[str, JsonValue] = {
        "id": "a",
        "revision": "b",
        "decision": "approved",
    }
    result = await refused(
        Unsure(),
        {"decide": "outcome_unknown"},
        calls(("decide", arguments)),
        tools=[decide],
    )
    assert "decide was not refused outcome_unknown" in result.failures


async def test_a_fixture_is_given_the_session_id_in_the_form_it_takes() -> None:
    given: list[tuple[str, str | None]] = []

    async def positional(session_id: str, /) -> None:
        given.append(("positional", session_id))

    async def either(session_id: str) -> None:
        given.append(("either", session_id))

    async def keyword(*, session_id: str) -> None:
        given.append(("keyword", session_id))

    async def nothing() -> None:
        given.append(("nothing", None))

    async def optional(*args: object, count: int = 1, **kwargs: object) -> None:
        assert (args, count, kwargs) == ((), 1, {})
        given.append(("optional", None))

    setup = {f.__name__: f for f in (positional, either, keyword, nothing, optional)}
    cases = parse_cases(
        "\n".join(json.dumps({"id": n, "prompt": "p", "setup": n}) for n in setup)
    )
    desk, frames = Desk(), Frames()
    port = RecordingPort(ScriptedModel([DONE] * len(cases)))
    host = await desk_host(desk, frames, ["alex"])
    async with agent_runtime(host, frames, port, agent_settings()) as runtime:
        results = await run_cases(
            runtime, port, cases, actor=Actor("alex", "c"), setup=setup
        )
    assert [r.outcome for r in results] == ["passed"] * 5
    sessions = [r.tags.session_id for r in port.requests]
    assert given == [
        ("positional", sessions[0]),
        ("either", sessions[1]),
        ("keyword", sessions[2]),
        ("nothing", None),
        ("optional", None),
    ]
