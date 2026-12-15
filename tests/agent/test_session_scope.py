"""A session's held scope (CONTRACT-033 Session scope): the host sets it once, no client can,
and the application's hook sees it with the session id at every gate and at dispatch."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest
from agent_support import (
    Desk,
    Frames,
    agent_runtime,
    agent_settings,
    desk_host,
    postgres_storage,
)
from batten.contracts import Actor
from batten.tether import AgentRequest, AgentRuntime, provision_agent_store
from pgsupport import LOGIN, PROVISIONER, PgServer, q
from pydantic import JsonValue
from tether.client import (
    Answer,
    ExecutionDenied,
    ModelResponse,
    ProvidedStorage,
    ToolCall,
)
from tether.models.testing import ScriptedModel

ALEX, SAM = Actor("alex", "cookie-a"), Actor("sam", "cookie-s")
AGENT = "desk-assistant"
HELD: dict[str, tuple[str, ...]] = {"workspace": ("A",)}


def call(name: str, arguments: dict[str, JsonValue]) -> ModelResponse:
    return ModelResponse(
        tool_calls=(ToolCall(id="c1", name=name, arguments=arguments),),
        finish_reason="tool_calls",
    )


def final(text: str = "Done.") -> ModelResponse:
    return ModelResponse(content=text, finish_reason="stop")


class Hook:
    """The application's `authorize`: records every request and refuses what `refuse` names."""

    def __init__(self) -> None:
        self.seen: list[AgentRequest] = []
        self.refuse: Callable[[AgentRequest], bool] = lambda _: False

    async def __call__(self, request: AgentRequest) -> bool:
        self.seen.append(request)
        return not self.refuse(request)


@asynccontextmanager
async def composed(
    script: list[ModelResponse],
    hook: Hook,
    *,
    desk: Desk | None = None,
    storage: ProvidedStorage | None = None,
    frames: Frames | None = None,
    **agent: object,
) -> AsyncGenerator[AgentRuntime]:
    frames = frames or Frames()
    host = await desk_host(desk or Desk(), frames, ["alex", "sam"])
    async with agent_runtime(
        host,
        frames,
        ScriptedModel(script),
        agent_settings(**agent),
        authorize=hook,
        storage=storage,
    ) as runtime:
        yield runtime


async def test_every_gate_and_the_dispatch_name_the_session_and_its_scope() -> None:
    desk, hook = Desk(), Hook()
    row = desk.add("sam", "Fabricated lamp")
    decide: dict[str, JsonValue] = {
        "id": row["id"],
        "revision": row["revision"],
        "decision": "approved",
    }
    script = [call("decide", decide), final()]
    async with composed(script, hook, desk=desk, approval="manual") as runtime:
        session = await runtime.start_session(ALEX, AGENT, HELD)
        assert [(r.resource, r.session_id, r.held) for r in hook.seen] == [
            ("owner:alex", None, HELD),
            (session, session, HELD),
        ]
        hook.seen.clear()

        client = runtime.client(ALEX)
        assert (await client.get(session)).summary.spec_id == AGENT
        waiting = await (await client.send(session, "Decide it")).result()
        handle = await client.confirm(
            session, waiting.pending[0].invocation_id, Answer(approved=True)
        )
        assert handle is not None
        assert (await handle.result()).stop_reason == "final"
        await client.history(session)
        async for _ in client.follow(session_id=session, since=0):
            break
    assert desk.changes == 1
    actions = {r.action for r in hook.seen}
    assert actions >= {"read_session", "call_model", "call_tool", "approve", "dispatch"}
    assert {(r.session_id, tuple(r.held.items())) for r in hook.seen} == {
        (session, tuple(HELD.items()))
    }


async def test_two_sessions_at_once_keep_their_own_scope() -> None:
    hook = Hook()
    async with composed([call("list", {}), final(), final()], hook) as runtime:
        client = runtime.client(ALEX)
        first = await runtime.start_session(ALEX, AGENT, HELD)
        second = await runtime.start_session(ALEX, AGENT, {"workspace": ["B"]})
        turns = [await client.send(s, "hello") for s in (first, second)]
        for turn in turns:
            await turn.result()
    scopes = {(r.session_id, r.held["workspace"]) for r in hook.seen if r.session_id}
    assert scopes == {(first, ("A",)), (second, ("B",))}


async def test_a_client_cannot_set_or_change_a_scope_and_its_session_holds_none() -> (
    None
):
    hook = Hook()
    claimed: Mapping[str, JsonValue] = {"held": {"workspace": ["B"]}}
    async with composed([final()], hook) as runtime:
        client = runtime.client(ALEX)
        with pytest.raises(ExecutionDenied, match="managed_setting"):
            await client.create(spec=AGENT, settings=claimed)
        session = await runtime.start_session(ALEX, AGENT, HELD)
        with pytest.raises(ExecutionDenied, match="managed_setting"):
            await client.update(session, settings=claimed)
        await client.update(session, title="Fabricated title")
        assert (await client.get(session)).settings["held"] == {"workspace": ["A"]}

        own = (await client.create(spec=AGENT)).id
        hook.seen.clear()
        await (await client.send(own, "hello")).result()
    assert {(r.session_id, len(r.held)) for r in hook.seen} == {(own, 0)}


async def test_the_hook_decides_whether_a_session_may_start() -> None:
    hook, frames = Hook(), Frames()
    hook.refuse = lambda r: "B" in r.held.get("workspace", ())
    async with composed([], hook, frames=frames) as runtime:
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await runtime.start_session(ALEX, AGENT, {"workspace": ["B"]})
        assert (await runtime.client(ALEX).list()).items == ()
        session = await runtime.start_session(ALEX, AGENT, HELD)
    (frame,) = frames.of(f"agent:session:{AGENT}")
    assert frame == ("alex", frame[1], session, "session_started", False)


async def test_a_revoked_scope_closes_the_session_to_reads_and_turns() -> None:
    hook = Hook()
    async with composed([final()], hook) as runtime:
        session = await runtime.start_session(ALEX, AGENT, HELD)
        client = runtime.client(ALEX)
        await (await client.send(session, "hello")).result()
        hook.refuse = lambda r: "A" in r.held.get("workspace", ())
        for attempt in (client.get(session), client.send(session, "again")):
            with pytest.raises(ExecutionDenied, match="policy_denied"):
                await attempt


async def test_a_ref_returns_the_session_only_for_the_same_scope_and_person() -> None:
    hook = Hook()
    async with composed([], hook) as runtime:
        session = await runtime.start_session(ALEX, AGENT, HELD, ref="r1")
        assert await runtime.start_session(ALEX, AGENT, HELD, ref="r1") == session
        with pytest.raises(ValueError, match="session_ref_conflict"):
            await runtime.start_session(ALEX, AGENT, {"workspace": ["B"]}, ref="r1")
        assert await runtime.start_session(SAM, AGENT, HELD, ref="r1") != session
        # A client that takes a ref first cannot make the host hand out an unscoped session.
        await runtime.client(ALEX).create(ref="r2", spec=AGENT)
        with pytest.raises(ValueError, match="session_ref_conflict"):
            await runtime.start_session(ALEX, AGENT, HELD, ref="r2")


async def test_a_ref_never_returns_another_agents_session() -> None:
    hook, frames = Hook(), Frames()
    (first,) = cast(list[dict[str, object]], agent_settings()["agents"])
    settings = {"agents": [first, {**first, "id": "second"}]}
    host = await desk_host(Desk(), frames, ["alex"])
    async with agent_runtime(
        host, frames, ScriptedModel([]), settings, authorize=hook
    ) as runtime:
        session = await runtime.start_session(ALEX, AGENT, HELD, ref="r1")
        with pytest.raises(ValueError, match="session_ref_conflict"):
            await runtime.start_session(ALEX, "second", HELD, ref="r1")
        assert await runtime.start_session(ALEX, AGENT, HELD, ref="r1") == session
    assert frames.of("agent:session:second") == []


async def test_the_hook_can_refuse_the_session_a_ref_finds() -> None:
    hook, frames = Hook(), Frames()
    async with composed([], hook, frames=frames) as runtime:
        session = await runtime.start_session(ALEX, AGENT, HELD, ref="r1")
        hook.refuse = lambda r: r.session_id == session
        with pytest.raises(ExecutionDenied, match="policy_denied"):
            await runtime.start_session(ALEX, AGENT, HELD, ref="r1")
        await runtime.start_session(ALEX, AGENT, HELD, ref="r2")
    assert [f[2] for f in frames.of(f"agent:session:{AGENT}")].count(session) == 1


@pytest.mark.parametrize(
    "held", [{}, {"workspace": []}, {"workspace": "A"}, {"Workspace": ["A"]}]
)
async def test_an_invalid_scope_or_agent_starts_nothing(held: Any) -> None:
    hook = Hook()
    async with composed([], hook) as runtime:
        with pytest.raises(ValueError, match="invalid held scope"):
            await runtime.start_session(ALEX, AGENT, held)
        with pytest.raises(ValueError, match="unknown agent"):
            await runtime.start_session(ALEX, "nobody", HELD)
    assert hook.seen == []


@pytest.mark.integration
async def test_another_instance_reads_the_scope_from_the_store(
    pg_server: PgServer,
) -> None:
    database = "agent_" + os.urandom(4).hex()
    pg_server.execute(q(f"CREATE DATABASE {database}"))
    pg_server.execute(q(f"GRANT CREATE ON DATABASE {database} TO {PROVISIONER}"))
    await provision_agent_store(
        pg_server.conninfo(PROVISIONER, database), runtime_role=LOGIN
    )
    conninfo = pg_server.conninfo(LOGIN, database)
    async with postgres_storage(conninfo, "batten_agent") as store:
        async with composed([], Hook(), storage=store.storage) as runtime:
            session = await runtime.start_session(ALEX, AGENT, HELD, ref="r1")
    hook = Hook()
    async with postgres_storage(conninfo, "batten_agent") as store:
        script = [call("list", {}), final()]
        async with composed(script, hook, storage=store.storage) as runtime:
            assert await runtime.start_session(ALEX, AGENT, HELD, ref="r1") == session
            hook.seen.clear()
            client = runtime.client(ALEX)
            result = await (await client.send(session, "hello")).result()
    assert result.stop_reason == "final"
    assert "dispatch" in {r.action for r in hook.seen}
    assert all((r.session_id, r.held) == (session, HELD) for r in hook.seen)
