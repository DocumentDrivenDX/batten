"""The evaluation runner on the desk double (unit): parsing, checks and skipped live cases."""

from __future__ import annotations

import pytest
from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from batten.contracts import Actor
from batten.tether import EvalError, RecordingPort, parse_cases, run_cases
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
