"""CONTRACT-035 conformance 6 and 7: an agent session that holds `workspace:A`.

The neutral application of the entitlement tests: `item` in `workspace`. Ada is entitled to
both workspaces."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from agent_support import Frames, agent_runtime, agent_settings
from batten.contracts import Actor, audit_facts
from batten.tether import AgentBindingConfig, AgentRequest, AgentRuntime, Attributes
from entitled import ADA, OPERATIONS, Application, row
from pydantic import JsonValue
from tether.client import ExecutionDenied, ModelResponse, ProvidedStorage, ToolCall
from tether.models.testing import ScriptedModel

AGENT = "desk-assistant"
A: dict[str, tuple[str, ...]] = {"workspace": ("A",)}
REFUSAL = f"agent:refusal:{AGENT}"
GATE = "agent:refusal:unknown"
IN_A = row("ada", "workspace", "A", action="*")
IN_B = row("ada", "workspace", "B", action="*")
TOOLS = [
    {
        "operation": "change",
        "description": "Change one fabricated item.",
        "schema": {"type": "object", "properties": {"item": {"type": "string"}}},
    }
]


class ResourceFrames(Frames):
    """Frames, and the resource each refusal names."""

    def __init__(self) -> None:
        super().__init__()
        self.resources: list[Mapping[str, object]] = []
        self.on_refusal: Callable[[], None] = lambda: None

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        await super().capture(actor, operation, invocation, status, mutation)
        facts = audit_facts()
        if operation == REFUSAL:
            self.on_refusal()
        if operation.startswith("agent:refusal:") and facts is not None:
            self.resources.append(facts.attributes)


def change(item: str | None, **claims: JsonValue) -> ModelResponse:
    arguments = claims if item is None else {**claims, "item": item}
    call = ToolCall(id=f"c-{item}", name="change", arguments=arguments)
    return ModelResponse(tool_calls=(call,), finish_reason="tool_calls")


DONE = ModelResponse(content="Done.", finish_reason="stop")


class World:
    def __init__(self, *script: ModelResponse) -> None:
        self.app, self.frames = Application(IN_A, IN_B), ResourceFrames()
        self.app.parents["sibling"] = "A"
        self.model = ScriptedModel([*script, DONE])
        self.hook: list[AgentRequest] = []
        self.on_hook: Callable[[AgentRequest], bool] = lambda _: True
        self.before_dispatch: Callable[[], None] = lambda: None
        self.attributes: Attributes | None = None
        self.config: AgentBindingConfig | None = None

    async def guard(self, operation: str) -> bool:
        """The tool's ledger check runs inside Tether's `before_call`, after its last gate
        and just before the entitlement check."""
        if operation.startswith("agent:tool:"):
            self.before_dispatch()
        return True

    async def authorize(self, request: AgentRequest) -> bool:
        self.hook.append(request)
        return self.on_hook(request)

    @asynccontextmanager
    async def open(
        self, storage: ProvidedStorage | None = None
    ) -> AsyncGenerator[AgentRuntime]:
        async with (
            self.app.host() as host,
            agent_runtime(
                host,
                self.frames,
                self.model,
                agent_settings(tools=TOOLS),
                operations=OPERATIONS,
                facts={},
                guard=self.guard,
                authorize=self.authorize,
                storage=storage,
                attributes=self.attributes,
                config=self.config,
            ) as runtime,
        ):
            yield runtime

    async def turn(
        self, held: Mapping[str, tuple[str, ...]] | None = A, actor: Actor = ADA
    ) -> str:
        """One turn in a session that holds `held`; None is a session a client created."""
        async with self.open() as runtime:
            client = runtime.client(actor)
            if held is None:
                session = (await client.create(spec=AGENT)).id
            else:
                session = await runtime.start_session(actor, AGENT, held)
            result = await (await client.send(session, "hello")).result()
        return result.stop_reason

    @property
    def changed(self) -> list[object]:
        return [c.inputs["item"] for c in self.app.ran]

    def revoke(self) -> None:
        self.app.rows = [IN_B]

    def fail(self) -> None:
        self.app.rows_error = RuntimeError("fabricated failure")

    def restore(self) -> None:
        self.app.rows, self.app.rows_error = [IN_A, IN_B], None

    def told(self, step: int = 1) -> str:
        return self.model.requests[step].messages[-1].content

    def refusals(self, operation: str) -> list[str]:
        return [f[3] for f in self.frames.of(operation)]


async def test_a_record_of_another_workspace_is_outside_the_scope() -> None:
    """Case 6: the person may change `two`, and the arguments claim it is in A."""
    world = World(change("two", workspace="A", parent_id="A"), change("one"))
    assert await world.turn() == "final"
    assert world.told() == "x.batten.denied"
    assert world.refusals(REFUSAL) == ["outside_scope tool=change"]
    assert world.frames.resources == [
        {"resource_kind": "item", "resource_action": "change", "resource_id": "two"}
    ]
    assert world.changed == ["one"]


async def test_an_excluded_record_is_refused_and_the_session_goes_on() -> None:
    world = World(change("sibling"), change("one"))
    world.app.rows.append(row("ada", "item", "sibling", "deny", action="*"))
    assert await world.turn() == "final"
    assert world.told() == "x.batten.denied"
    assert world.refusals(REFUSAL) == ["excluded tool=change"]
    assert world.changed == ["one"]


@pytest.mark.parametrize(
    ("id", "reason"), [("missing", "not_entitled"), (None, "resource_required")]
)
async def test_a_record_that_cannot_be_resolved_or_is_not_named(
    id: str | None, reason: str
) -> None:
    world = World(change(id))
    assert await world.turn() == "final"
    assert world.told() == "x.batten.denied"
    assert world.refusals(REFUSAL) == [f"{reason} tool=change"]
    assert world.changed == []


async def test_a_session_about_an_item_does_not_reach_its_workspace_or_sibling() -> (
    None
):
    world = World(change("sibling"), change("one"))
    assert await world.turn({"item": ("one",)}) == "final"
    assert world.refusals(REFUSAL) == ["outside_scope tool=change"]
    assert world.changed == ["one"]


async def test_a_session_that_holds_nothing_is_decided_as_a_plain_call() -> None:
    world = World(change("two"), change("sibling"))
    world.app.rows.append(row("ada", "item", "sibling", "deny", action="*"))
    assert await world.turn(None) == "final"
    assert world.changed == ["two"]
    assert world.refusals(REFUSAL) == ["excluded tool=change"]


async def test_a_revoked_scope_is_refused_at_the_next_policy_gate() -> None:
    """Case 7, at a gate: the row goes after the first turn."""
    world = World()
    async with world.open() as runtime:
        session = await runtime.start_session(ADA, AGENT, A)
        client = runtime.client(ADA)
        await (await client.send(session, "hello")).result()
        world.revoke()
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await client.send(session, "again")
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await client.entries(session)
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await runtime.start_session(ADA, AGENT, A)
    assert world.refusals(GATE) == ["not_entitled gate=read_session"] * 3
    assert world.frames.of(GATE)[0][2] == session
    assert len(world.model.requests) == 1


async def test_a_scope_revoked_in_a_turn_ends_it_at_the_call_model_gate() -> None:
    world = World(change("one"))

    def revoke(request: AgentRequest) -> bool:
        if request.action == "dispatch":
            world.revoke()
        return True

    world.on_hook = revoke
    with pytest.raises(ExecutionDenied, match="policy_denied"):
        await world.turn()  # the result cannot be read either
    assert len(world.model.requests) == 1
    assert world.refusals(GATE)[0].startswith("not_entitled gate=")


async def test_a_scope_revoked_after_the_last_gate_is_refused_at_dispatch() -> None:
    """Case 7, at dispatch. The scope comes back once refused, so the turn can end."""
    world = World(change("one"))
    world.before_dispatch = world.revoke
    world.frames.on_refusal = world.restore
    assert await world.turn() == "final"
    assert world.told() == "x.batten.denied"
    assert world.refusals(REFUSAL) == ["not_entitled tool=change"]
    assert world.frames.resources[0]["resource_kind"] == "workspace"
    assert world.refusals(GATE) == [] and world.changed == []


async def test_a_failed_check_never_allows() -> None:
    world = World(change("one"))
    world.before_dispatch = world.fail
    world.frames.on_refusal = world.restore
    assert await world.turn() == "final"
    assert world.told() == "x.batten.policy_unavailable"
    assert world.refusals(REFUSAL) == ["entitlement_unavailable tool=change"]
    assert world.changed == []

    world = World()
    world.fail()
    with pytest.raises(ExecutionDenied, match="policy_unavailable"):
        await world.turn()


async def test_the_applications_hook_runs_after_the_check_and_can_still_refuse() -> (
    None
):
    world = World(change("two"), change("one"))
    world.on_hook = lambda r: r.action != "dispatch"
    assert await world.turn() == "final"
    dispatched = [r for r in world.hook if r.action == "dispatch"]
    assert [r.arguments for r in dispatched] == [{"item": "one"}]
    assert world.changed == []
    assert world.refusals(REFUSAL) == [
        "outside_scope tool=change",
        "denied tool=change",
    ]
    assert {(r.session_id is None, r.held == A) for r in world.hook} == {
        (True, True),
        (False, True),
    }


async def test_a_job_changes_no_record_in_a_session_that_holds_something() -> None:
    """`decide` allows a batch actor without resolving the record, so nothing shows that the
    record is in scope."""
    world = World(change("one"))
    assert await world.turn(actor=replace(ADA, kind="batch")) == "final"
    assert world.refusals(REFUSAL) == ["outside_scope tool=change"]
    assert world.changed == []
