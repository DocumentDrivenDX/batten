"""The host's attributes on an agent's frames, on the real approval desk: PostgreSQL through
pgserver, Tether's scripted model and the local host's own audit log (CONTRACT-001)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

import pytest
from agent_support import Frames, agent_runtime, agent_settings, binding
from approval_desk.agent import SETTINGS
from batten.hosting.local import LocalRuntime
from batten.tether import AgentBindingConfig, AgentCall, Attributes
from test_agent_sessions import SECRET, call, denying, final
from test_desk_tools_native import desk as desk  # the fixture
from test_desk_tools_native import signed_in, submitted
from tether.client import Answer, ModelResponse
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration
TITLE = "Fabricated private title marker"
Guard = Callable[[str], Awaitable[bool]]


async def attributes(asked: AgentCall) -> Mapping[str, object]:
    return {"area": "A-1", "revision": 3, "operation": asked.operation or "none"}


async def broken(asked: AgentCall) -> Mapping[str, object]:
    raise OSError("fabricated secret detail")


async def slow(asked: AgentCall) -> Mapping[str, object]:
    await asyncio.sleep(30)
    return {}


async def frames_of(
    local: LocalRuntime,
    script: Sequence[ModelResponse],
    given: Attributes,
    *,
    settings: Mapping[str, object] = SETTINGS,
    guard: Guard | None = None,
    config: AgentBindingConfig | None = None,
) -> list[dict[str, Any]]:
    """One turn of the signed-in reviewer, and the agent's frames from the host's log."""
    async with agent_runtime(
        local.host,
        cast(Frames, local.observations),
        ScriptedModel(list(script)),
        settings,
        guard=guard,
        attributes=given,
        config=config,
    ) as runtime:
        client = runtime.client(signed_in(local, "blake"))
        session = await client.create(spec="desk-assistant")
        ended = await (await client.send(session.id, SECRET)).result()
        for asked in ended.pending:
            handle = await client.confirm(
                session.id, asked.invocation_id, Answer(approved=True)
            )
            assert handle is not None
            await handle.result()
    log = (local.settings.data / "audit.jsonl").read_text()
    assert SECRET not in log and TITLE not in log and "secret detail" not in log
    frames = [json.loads(line) for line in log.splitlines()]
    return [f for f in frames if f.get("operation", "").startswith("agent:")]


def found(frames: list[dict[str, Any]], kind: str, status: str) -> dict[str, Any]:
    (frame,) = [
        f
        for f in frames
        if f["operation"] == f"agent:{kind}:desk-assistant" and status in f["status"]
    ]
    return frame


async def test_a_tool_call_and_a_state_change_carry_the_attributes(
    desk: LocalRuntime,
) -> None:
    row = await submitted(desk, TITLE)
    decision = {"id": row["id"], "revision": row["revision"], "decision": "approved"}
    script = [call("decide", {**decision}), final("Decided.")]
    frames = await frames_of(desk, script, attributes)
    for status in ("status=started", "status=ok"):
        assert found(frames, "tool_call", status)["attributes"] == {
            "area": "A-1",
            "revision": 3,
            "operation": "decide",
        }
    state = found(frames, "state", "state_entered state=decide")
    assert state["attributes"] == {"area": "A-1", "revision": 3, "operation": "none"}
    assert row["id"] not in json.dumps(frames)


async def test_refusals_at_a_policy_gate_and_at_dispatch_carry_the_attributes(
    desk: LocalRuntime,
) -> None:
    script = [call("list", {}), final()]
    frames = await frames_of(
        desk, script, attributes, guard=denying("agent:tool:desk-assistant:list")
    )
    refusal = found(frames, "refusal", "permission_unbound tool=list")
    assert refusal["attributes"]["operation"] == "list"
    frames = await frames_of(
        desk, script, attributes, guard=denying("model:stream:assistant")
    )
    refusal = found(frames, "authorization", "action=call_model allowed=false")
    assert refusal["attributes"]["area"] == "A-1" and "omitted" not in refusal


@pytest.mark.parametrize("given", [broken, slow])
async def test_a_lookup_that_fails_leaves_the_frames_written_without_attributes(
    desk: LocalRuntime, given: Attributes
) -> None:
    script = [call("list", {}), call("get", {"id": "x"}, "c2"), final()]
    frames = await frames_of(
        desk,
        script,
        given,
        settings=agent_settings(),
        guard=denying("agent:tool:desk-assistant:get"),
        config=replace(binding(), fact_timeout_seconds=1.5),
    )
    for kind, status in (
        ("tool_call", "status=ok"),
        ("refusal", "permission_unbound tool=get"),
        ("turn", "stop_reason=final"),
    ):
        frame = found(frames, kind, status)
        assert frame["omitted"] == ["attributes"] and "attributes" not in frame
