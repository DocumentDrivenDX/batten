"""The host's attributes on every frame of an agent, and what a slow or failing lookup may do
(CONTRACT-001, CONTRACT-033 Audit). Fabricated desk double, in-memory session store."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, cast

import pytest
from agent_support import (
    AgentRuntime,
    Desk,
    Frames,
    agent_runtime,
    agent_settings,
    binding,
    desk_host,
)
from approval_desk.agent import SETTINGS
from batten.contracts import Actor, AuditFacts, audit_facts, audited
from batten.tether import AgentCall, Attributes, FactContext, ObservationsAudit
from batten.tether import _audit as audit_module
from entitled import ADA
from test_agent_sessions import ALEX, SAM, SECRET, call, denying, final
from test_session_entitlements import (
    AGENT,
    GATE,
    REFUSAL,
    ResourceFrames,
    World,
    change,
)
from test_session_entitlements import A as HELD_A
from tether.client import (
    AuditContext,
    ExecutionDenied,
    ExecutionLimits,
    ModelResponse,
)
from tether.models.testing import ScriptedModel

KNOWN = {"area": "A-1", "revision": 3}


@dataclass
class Described(Frames):
    """Frames with the facts each was written under."""

    facts: list[tuple[dict[str, Any], tuple[str, ...]]] = field(default_factory=list)

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        await super().capture(actor, operation, invocation, status, mutation)
        known = audit_facts()
        self.facts.append(
            (dict(known.attributes), known.omitted) if known is not None else ({}, ())
        )

    def agent(self) -> list[tuple[str, str, dict[str, Any], tuple[str, ...]]]:
        """Operation, status, attributes and omitted slots of each frame of the agent."""
        return [
            (item[1], item[3], *known)
            for item, known in zip(self.items, self.facts, strict=True)
            if item[1].startswith(("agent:", "model:"))
        ]


async def broken(asked: AgentCall) -> Mapping[str, object]:
    raise OSError("fabricated secret detail")


async def slow(asked: AgentCall) -> Mapping[str, object]:
    await asyncio.sleep(30)
    return KNOWN


async def stubborn(asked: AgentCall) -> Mapping[str, object]:
    """Outlasts its cancellation, as a lookup that waits for a worker thread does."""
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(3)
    return KNOWN


async def cancelled(asked: AgentCall) -> Mapping[str, object]:
    raise asyncio.CancelledError


async def misnamed(asked: AgentCall) -> Mapping[str, object]:
    return {"Not A Slot": "x"}


async def ready(context: FactContext) -> bool:
    return True


async def turn(
    runtime: AgentRuntime, actor: Actor = ALEX, text: str = SECRET
) -> tuple[str, str]:
    client = runtime.client(actor)
    session = await client.create(spec="desk-assistant")
    result = await (await client.send(session.id, text)).result()
    return session.id, result.stop_reason


async def test_every_frame_of_a_session_is_described_from_ids_alone() -> None:
    asked: list[AgentCall] = []

    async def attributes(call_: AgentCall) -> Mapping[str, object]:
        asked.append(call_)
        return KNOWN

    desk, frames = Desk(), Described()
    row = desk.add("sam", "Fabricated private title marker")
    model = ScriptedModel([call("get", {"id": row["id"]}), final("a reply marker")])
    host = await desk_host(desk, frames, ["alex", "sam"])
    async with agent_runtime(
        host,
        frames,
        model,
        SETTINGS,
        facts={"awaiting_me": ready},
        attributes=attributes,
    ) as runtime:
        session, stop = await turn(runtime)
    assert stop == "final"
    written = frames.agent()
    sessionless = [f for f in written if f[2:] == ({}, ())]
    # Creating a session is checked before it has an id: there is nothing to describe yet.
    assert {f[0] for f in sessionless} == {"agent:authorization:unknown"}
    assert written.index(sessionless[-1]) < 4
    rest = [f for f in written if f not in sessionless]
    assert all(f[2:] == (KNOWN, ()) for f in rest)
    assert {f[0].rsplit(":", 1)[0] for f in rest} >= {
        "agent:turn",
        "agent:model_call",
        "agent:tool_call",
        "agent:authorization",
        "agent:state",
        "model:stream",
    }
    assert {c.session for c in asked} == {session}
    assert {c.agent for c in asked} == {"desk-assistant", None}
    assert {c.operation for c in asked} == {"get", None}
    assert all(c.actor == ALEX for c in asked)
    for marker in (SECRET, row["id"], row["title"], "a reply marker"):
        assert marker not in repr(asked)


async def test_a_refusal_at_a_policy_gate_and_one_at_dispatch_are_described() -> None:
    for refused, operation, status in (
        (
            "model:stream:assistant",
            "agent:authorization:desk-assistant",
            "authorization action=call_model allowed=false reason=policy_denied",
        ),
        (
            "agent:tool:desk-assistant:list",
            "agent:refusal:desk-assistant",
            "permission_unbound tool=list",
        ),
        (
            "agent:session:desk-assistant",
            "agent:refusal:desk-assistant",
            "permission_unbound",
        ),
    ):
        asked: list[AgentCall] = []

        async def attributes(call_: AgentCall) -> Mapping[str, object]:
            asked.append(call_)
            return KNOWN

        desk, frames = Desk(), Described()
        host = await desk_host(desk, frames, ["alex"])
        async with agent_runtime(
            host,
            frames,
            ScriptedModel([call("list", {}), final()]),
            agent_settings(),
            guard=denying(refused),
            attributes=attributes,
        ) as runtime:
            await turn(runtime)
        (found,) = [
            f for f in frames.agent() if f[0] == operation and f[1].startswith(status)
        ]
        assert found[2:] == (KNOWN, ())
        assert any(c.operation == "list" for c in asked) == ("tool" in status)
        assert desk.calls == []


async def test_a_request_for_another_persons_session_is_described_as_the_asker() -> (
    None
):
    asked: list[AgentCall] = []

    async def attributes(call_: AgentCall) -> Mapping[str, object]:
        asked.append(call_)
        return KNOWN

    frames = Described()
    host = await desk_host(Desk(), frames, ["alex", "sam"])
    async with agent_runtime(
        host, frames, ScriptedModel([final()]), agent_settings(), attributes=attributes
    ) as runtime:
        session, _ = await turn(runtime)
        with pytest.raises(Exception):
            await runtime.client(SAM).get(session)
    sams = [c for c in asked if c.actor.subject == "sam"]
    assert sams and {(c.session, c.agent, c.turn) for c in sams} == {
        (session, None, None)
    }


@pytest.mark.parametrize("attributes", [broken, slow, stubborn, cancelled, misnamed])
async def test_a_lookup_that_fails_or_is_slow_loses_no_frame_and_changes_no_outcome(
    attributes: Attributes,
) -> None:
    """The limits are the defaults of production in miniature: the lookup's is longer than
    Tether's one second for a delivery, and a hook's is shorter than the lookup's."""

    async def run(given: Attributes | None) -> tuple[str, Described, Desk]:
        desk, frames = Desk(), Described()
        config = replace(
            binding(),
            fact_timeout_seconds=1.5,
            execution_limits=ExecutionLimits(hook_timeout_seconds=1),
        )
        host = await desk_host(desk, frames, ["alex"])
        async with agent_runtime(
            host,
            frames,
            ScriptedModel([call("list", {}), call("get", {"id": "x"}, "c2"), final()]),
            SETTINGS,
            guard=denying("agent:tool:desk-assistant:get"),
            facts={"awaiting_me": ready},
            attributes=given,
            config=config,
        ) as runtime:
            _, stop = await turn(runtime)
        return stop, frames, desk

    stop, plain, _ = await run(None)
    again, found, desk = await run(attributes)
    assert (stop, again) == ("final", "final")
    assert [c.operation for c in desk.calls] == ["list"]

    def kinds(frames: Described, prefix: str) -> list[tuple[str, str]]:
        return [
            (operation, status.split(" ", 2)[0])
            for operation, status, *_ in frames.agent()
            if operation.startswith(prefix)
        ]

    for prefix in ("agent:state", "agent:refusal", "model:", "agent:t", "agent:a"):
        assert kinds(found, prefix) == kinds(plain, prefix) != []
    described = [f for f in found.agent() if f[2:] != ({}, ())]
    assert len(described) > 10
    assert all(f[2:] == ({}, ("attributes",)) for f in described)
    assert "fabricated secret detail" not in repr(found.items)


@pytest.mark.parametrize("lookup", ["known", "slow"])
async def test_starting_a_session_about_a_resource_is_described_and_never_refused(
    lookup: str,
) -> None:
    """The lookup may take longer than the start itself is allowed."""
    asked: list[AgentCall] = []

    async def attributes(call_: AgentCall) -> Mapping[str, object]:
        asked.append(call_)
        return KNOWN if lookup == "known" else await slow(call_)

    frames, config = Described(), binding()
    config = replace(
        config,
        fact_timeout_seconds=1.0,
        client_limits=config.client_limits.model_copy(
            update={"read_timeout_seconds": 0.5}
        ),
    )
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(
        host,
        frames,
        ScriptedModel([]),
        agent_settings(),
        attributes=attributes,
        config=config,
    ) as runtime:
        session = await runtime.start_session(
            ALEX, "desk-assistant", {"workspace": ["W-1"]}
        )
    (started,) = [f for f in frames.agent() if f[1] == "session_started"]
    expected = (KNOWN, ()) if lookup == "known" else ({}, ("attributes",))
    assert started[2:] == expected
    assert AgentCall(ALEX, "desk-assistant", session, None) in asked
    assert "W-1" not in repr(asked) + repr(frames.items)


def entitled(lookup: str, *script: ModelResponse) -> tuple[World, Described]:
    """A host with entitlements, whose lookup answers, fails, or outlasts a gate's limit."""

    async def attributes(asked: AgentCall) -> Mapping[str, object]:
        # `resource_id` is the binding's own slot on a refusal: the application cannot hide it.
        return {**KNOWN, "resource_id": "mine"}

    world, frames, config = World(*script), Described(), binding()
    world.frames = cast(ResourceFrames, frames)
    world.attributes = {"known": attributes, "broken": broken, "slow": slow}[lookup]
    world.config = replace(
        config,
        fact_timeout_seconds=1.0,
        client_limits=config.client_limits.model_copy(
            update={"read_timeout_seconds": 0.5}
        ),
    )
    return world, frames


@pytest.mark.parametrize("lookup", ["known", "broken", "slow"])
async def test_an_entitlement_refusal_at_dispatch_keeps_its_resource_and_attributes(
    lookup: str,
) -> None:
    world, frames = entitled(lookup, change("two"), change("one"))
    assert await world.turn() == "final"
    assert world.told() == "x.batten.denied" and world.changed == ["one"]
    (refusal,) = [f for f in frames.agent() if f[0] == REFUSAL]
    resource = {
        "resource_kind": "item",
        "resource_action": "change",
        "resource_id": "two",
    }
    assert refusal[1:] == (
        "outside_scope tool=change",
        {**KNOWN, **resource} if lookup == "known" else resource,
        () if lookup == "known" else ("attributes",),
    )


@pytest.mark.parametrize("lookup", ["known", "broken", "slow"])
async def test_an_entitlement_refusal_at_a_gate_keeps_its_resource_and_attributes(
    lookup: str,
) -> None:
    """A slow lookup takes longer than Tether gives the gate, and the refusal stays a refusal."""
    world, frames = entitled(lookup)
    async with world.open() as runtime:
        session = await runtime.start_session(ADA, AGENT, HELD_A)
        world.revoke()
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await runtime.client(ADA).send(session, SECRET)
    (refusal,) = [f for f in frames.agent() if f[0] == GATE]
    resource = {
        "resource_kind": "workspace",
        "resource_action": "read",
        "resource_id": "A",
    }
    assert refusal[1:] == (
        "not_entitled gate=read_session",
        {**KNOWN, **resource} if lookup == "known" else resource,
        () if lookup == "known" else ("attributes",),
    )
    assert frames.of(GATE)[0][2] == session


async def test_a_turn_started_inside_another_call_takes_none_of_its_attributes() -> (
    None
):
    """A turn runs in a copy of the context it was started in, so the facts of the call around
    it reach the hook that refuses. The application refuses the second call."""
    world, frames = entitled("known", change("two"), change("one"))
    world.on_hook = lambda asked: asked.action != "dispatch"
    with audited(AuditFacts({"outer": "theirs"}, ("outer_omitted",))):
        assert await world.turn() == "final"
    assert [f[0] for f in frames.agent()].count(REFUSAL) == 2
    for _, _, found, omitted in frames.agent():
        assert "outer" not in found and omitted == ()


async def test_a_refused_start_names_its_resource_and_asks_for_no_attributes() -> None:
    """There is no session yet to describe."""
    world, frames = entitled("known")
    world.revoke()
    async with world.open() as runtime:
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await runtime.start_session(ADA, AGENT, HELD_A)
    (refusal,) = [f for f in frames.agent() if f[0] == GATE]
    assert refusal[2]["resource_id"] == "A" and "area" not in refusal[2]


def record(n: int) -> dict[str, Any]:
    context = AuditContext(
        actor="alex", event_id=f"e{n}", session_id="s-1", spec_id="desk-assistant"
    )
    return {
        "context": context,
        "kind": "tool_call",
        "detail": {"invocation_id": str(n)},
    }


async def test_frames_keep_their_order_when_lookups_end_in_another() -> None:
    frames, waits = Described(), iter([0.1, 0.0, 0.05])

    async def attributes(asked: AgentCall) -> Mapping[str, object]:
        await asyncio.sleep(next(waits))
        return KNOWN

    audit = ObservationsAudit(frames, attributes)
    for n in range(3):
        await audit.emit(**record(n))
    assert await audit.aclose()
    assert [f[3] for f in frames.items] == [
        f"tool_call invocation_id={n}" for n in range(3)
    ]
    assert frames.facts == [(KNOWN, ())] * 3


async def test_a_full_backlog_gives_up_the_lookups_and_keeps_the_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(audit_module, "BACKLOG", 4)
    frames = Described()
    audit = ObservationsAudit(frames, slow, 30.0)
    async with asyncio.timeout(5):
        for n in range(5):
            await audit.emit(**record(n))
    assert [f[3][-1] for f in frames.items] == list("01234")
    assert frames.facts == [({}, ("attributes",))] * 5


async def test_a_log_that_fails_or_hangs_is_stated_and_never_hangs_the_close(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(audit_module, "CLOSE_SECONDS", 0.0)

    class Stuck(Frames):
        async def capture(
            self,
            actor: Actor,
            operation: str,
            invocation: str,
            status: str,
            mutation: bool,
        ) -> None:
            await super().capture(actor, operation, invocation, status, mutation)
            if len(self.items) == 1:
                raise OSError("fabricated secret detail")
            await asyncio.sleep(30)

    async def attributes(asked: AgentCall) -> Mapping[str, object]:
        return KNOWN

    audit = ObservationsAudit(Stuck(), attributes, 0.1)
    await audit.emit(**record(0))
    await audit.emit(**record(1))
    assert not await audit.aclose()
    assert "agent frame not recorded: OSError" in caplog.text
    assert "agent frames not recorded at close: 1" in caplog.text
    assert "fabricated secret detail" not in caplog.text
