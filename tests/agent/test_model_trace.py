"""Agent model calls in the host's trace, with the agent's declared attributes (CONTRACT-001)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor, correlated
from batten.hosting.local.artifacts import LocalObservations
from batten.model import AliasBinding, AliasSpec, Budget, Request
from batten.model import Message as PlainMessage
from batten.tether import AgentCall, AliasModel, Attributes, TetherBackend
from test_model_alias import reply, request
from tether.client import ModelAttemptDenied
from tether.models.testing import ScriptedModel

TRACE, CALLER = "ab" * 16, "cd" * 8


async def engagement(call: AgentCall) -> Mapping[str, object]:
    assert call.actor.subject == "alex" and call.session and call.turn
    return {"engagement": "E-1", "workflow": call.agent, "area": ["a", "b"]}


KNOWN = {"engagement": "E-1", "workflow": "desk-assistant"}


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def alias(
    capture: Any,
    port: ScriptedModel,
    *,
    allowed: bool = True,
    attributes: Attributes = engagement,
) -> AliasModel:
    async def guard(operation: str) -> bool:
        return allowed

    bound = AliasBinding("fabricated-model", TetherBackend(port), Budget(10_000))
    return AliasModel(
        ModelBindingConfig({"assistant": bound}),
        [AliasSpec("assistant")],
        capture,
        guard,
        attributes,
        0.05,
    )


async def test_a_model_call_sends_its_own_span_and_carries_the_declared_attributes(
    tmp_path: Path,
) -> None:
    log, port = (
        LocalObservations(tmp_path, "desk", timeout_ms=1000),
        ScriptedModel([reply()]),
    )
    with correlated([f"00-{TRACE}-{CALLER}-01"]):
        _ = [item async for item in alias(log, port).stream(request())]
    await log.aclose()
    (span,) = lines(tmp_path / "spans.jsonl")
    audit = lines(tmp_path / "audit.jsonl")
    assert [f["status"] for f in audit] == ["started", "ok in=11 out=7"]
    assert port.requests[0].traceparent == f"00-{TRACE}-{span['span_id']}-01"
    assert (span["trace_id"], span["parent_id"]) == (TRACE, CALLER)
    for frame in audit:
        assert (frame["trace_id"], frame["span_id"]) == (TRACE, span["span_id"])
        assert frame["attributes"] == KNOWN
        assert frame["omitted"] == ["area"]  # a list: not one the slot can hold
    assert span["attributes"]["batten.attribute.engagement"] == "E-1"


async def test_a_refused_model_call_has_a_span_and_sends_nothing(
    tmp_path: Path,
) -> None:
    log, port = LocalObservations(tmp_path, "desk", timeout_ms=1000), ScriptedModel([])
    with pytest.raises(ModelAttemptDenied):
        _ = [item async for item in alias(log, port, allowed=False).stream(request())]
    await log.aclose()
    (span,) = lines(tmp_path / "spans.jsonl")
    (frame,) = lines(tmp_path / "audit.jsonl")
    assert (frame["status"], frame["span_id"]) == ("permission_denied", span["span_id"])
    assert frame["attributes"] == KNOWN and port.requests == []


async def test_a_stream_closed_from_another_task_still_ends_its_span(
    tmp_path: Path,
) -> None:
    log = LocalObservations(tmp_path, "desk", timeout_ms=1000)
    stream = alias(log, ScriptedModel([reply()])).stream(request())
    assert isinstance(stream, AsyncGenerator)
    await anext(stream)
    await asyncio.create_task(stream.aclose())
    await log.aclose()
    assert len(lines(tmp_path / "spans.jsonl")) == 1
    assert len(lines(tmp_path / "audit.jsonl")) == 2


async def test_a_call_sends_its_own_span_in_place_of_the_one_it_was_given(
    tmp_path: Path,
) -> None:
    log, port = (
        LocalObservations(tmp_path, "desk", timeout_ms=1000),
        ScriptedModel([reply()]),
    )
    given = request(traceparent=f"00-{TRACE}-{CALLER}-01")
    _ = [item async for item in alias(log, port).stream(given)]
    await log.aclose()
    (span,) = lines(tmp_path / "spans.jsonl")
    assert port.requests[0].traceparent == f"00-{span['trace_id']}-{span['span_id']}-01"
    assert CALLER not in str(port.requests[0].traceparent)


@pytest.mark.parametrize("allowed", [True, False])
async def test_a_span_that_cannot_close_never_hides_a_refusal(allowed: bool) -> None:
    class Broken(Frames):
        @asynccontextmanager
        async def scope(self, *_: object) -> AsyncGenerator[None]:
            yield
            raise OSError("fabricated")

    frames = Broken()
    with pytest.raises(ModelAttemptDenied) as refused:
        model = alias(frames, ScriptedModel([reply()]), allowed=allowed)
        _ = [item async for item in model.stream(request())]
    reason = "audit_unavailable" if allowed else "permission_denied"
    assert refused.value.reason == reason
    last = "ok in=11 out=7" if allowed else "permission_denied"
    assert frames.items[-1][3] == last


async def test_a_span_that_cannot_open_refuses_the_call() -> None:
    class Broken(Frames):
        @asynccontextmanager
        async def scope(self, *_: object) -> AsyncGenerator[None]:
            raise OSError("fabricated")
            yield

    frames, port = Broken(), ScriptedModel([reply()])
    with pytest.raises(ModelAttemptDenied) as refused:
        _ = [item async for item in alias(frames, port).stream(request())]
    assert refused.value.reason == "audit_unavailable" and port.requests == []
    assert [f[3] for f in frames.items] == ["audit_unavailable"]


async def test_a_provider_without_spans_sends_no_trace() -> None:
    class Plain:
        async def capture(self, *_: object) -> None:
            return None

    port = ScriptedModel([reply(), reply()])
    incoming = f"00-{TRACE}-{CALLER}-01"
    for given in (request(), request(traceparent=incoming)):
        with correlated([incoming]):
            _ = [item async for item in alias(Plain(), port).stream(given)]
    assert [r.traceparent for r in port.requests] == [None, None]
    await TetherBackend(second := ScriptedModel([reply()])).complete(
        Request("m", (PlainMessage("user", "hi"),), 8, None)
    )
    assert second.requests[0].traceparent is None


async def test_a_turn_records_the_attributes_its_host_gives(
    tmp_path: Path,
) -> None:
    log, port = (
        LocalObservations(tmp_path, "desk", timeout_ms=1000),
        ScriptedModel([reply()]),
    )
    settings = agent_settings()
    host = await desk_host(Desk(), cast(Frames, log), ["alex"])
    async with agent_runtime(
        host, cast(Frames, log), port, settings, attributes=engagement
    ) as runtime:
        client = runtime.client(Actor("alex", "cookie"))
        session = await client.create(spec="desk-assistant")
        await (await client.send(session.id, "hello")).result()
    await log.aclose()
    called = [
        f
        for f in lines(tmp_path / "audit.jsonl")
        if f["operation"] == "model:stream:assistant"
    ]
    assert [f["attributes"] for f in called] == [KNOWN] * 2
    sent = port.requests[0].traceparent
    assert sent == f"00-{called[0]['trace_id']}-{called[0]['span_id']}-01"


async def broken(call: AgentCall) -> Mapping[str, object]:
    raise OSError("fabricated secret detail")


async def slow(call: AgentCall) -> Mapping[str, object]:
    await asyncio.sleep(5)
    return {}


async def misnamed(call: AgentCall) -> Mapping[str, object]:
    return {"Not A Slot": "x"}


@pytest.mark.parametrize("attributes", [broken, slow, misnamed])
async def test_attributes_that_cannot_be_read_never_decide_the_call(
    tmp_path: Path, attributes: Attributes
) -> None:
    log, port = (
        LocalObservations(tmp_path, "desk", timeout_ms=1000),
        ScriptedModel([reply()]),
    )
    model = alias(log, port, attributes=attributes)
    assert [item async for item in model.stream(request())]
    await log.aclose()
    for frame in lines(tmp_path / "audit.jsonl"):
        assert frame["omitted"] == ["attributes"] and "attributes" not in frame
