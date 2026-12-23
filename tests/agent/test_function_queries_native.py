"""`authorize` and `attributes` read records as the session's person (CONTRACT-033), on the real
approval desk: PostgreSQL through pgserver, Tether's scripted model and the host's own log."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, cast

import psycopg
import pytest
from agent_support import Authorize, Frames, agent_runtime, agent_settings, binding
from batten.contracts import Actor
from batten.hosting.local import LocalRuntime
from batten.tether import AgentBindingConfig, AgentCall, AgentRequest, Attributes
from test_agent_sessions import call, final
from test_desk_tools_native import desk as desk  # the fixture
from test_desk_tools_native import signed_in, submitted
from tether.client import (
    ClientProtocol,
    ExecutionDenied,
    ExecutionLimits,
    ModelResponse,
)
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration
AGENT = "desk-assistant"


@asynccontextmanager
async def opened(
    local: LocalRuntime,
    actor: Actor,
    script: Sequence[ModelResponse],
    *,
    authorize: Authorize | None = None,
    attributes: Attributes | None = None,
    config: AgentBindingConfig | None = None,
) -> AsyncGenerator[tuple[ClientProtocol, ScriptedModel]]:
    """No web request and no token of the person: only the actor the host signed in."""
    model = ScriptedModel(list(script))
    async with agent_runtime(
        local.host,
        cast(Frames, local.observations),
        model,
        agent_settings(),
        authorize=authorize,
        attributes=attributes,
        config=config,
    ) as runtime:
        yield runtime.client(actor), model


async def turn(client: ClientProtocol) -> str:
    session = await client.create(spec=AGENT)
    return (await (await client.send(session.id, "hello")).result()).stop_reason


def frames(local: LocalRuntime, operation: str) -> list[dict[str, Any]]:
    log = (local.settings.data / "audit.jsonl").read_text().splitlines()
    return [f for f in map(json.loads, log) if f.get("operation") == operation]


def rows(result: Mapping[str, object]) -> list[dict[str, str]]:
    return cast(list[dict[str, str]], result["rows"])


async def visible(request: AgentRequest) -> bool:
    """Whether the person can read the record a call names."""
    if request.action != "dispatch":
        return True
    found = await request.query("get", {"id": (request.arguments or {})["id"]})
    return bool(rows(found.result))


async def test_authorize_decides_by_what_the_session_s_person_can_read(
    desk: LocalRuntime,
) -> None:
    row = await submitted(desk, "Fabricated lamp")
    script = [call("get", {"id": row["id"]}), final()]
    async with opened(desk, signed_in(desk, "blake"), script, authorize=visible) as one:
        assert await turn(one[0]) == "final"
        assert row["id"] in one[1].requests[1].messages[-1].content
    read = [f for f in frames(desk, "get") if f["status"] == "succeeded"]
    assert [f["actor"] for f in read] == ["blake", "blake"]  # the query, then the tool

    async with opened(desk, signed_in(desk, "casey"), script, authorize=visible) as one:
        assert await turn(one[0]) == "final"
        assert one[1].requests[1].messages[-1].content == "x.batten.denied"
    read = [f for f in frames(desk, "get") if f["actor"] == "casey"]
    assert {f["status"] for f in read} == {"started", "succeeded"} and len(read) == 2


def described(local: LocalRuntime) -> list[dict[str, Any]]:
    found = frames(local, "model:stream:assistant")
    assert found
    return found


async def test_attributes_read_a_record_and_the_frame_carries_them(
    desk: LocalRuntime,
) -> None:
    row = await submitted(desk, "Fabricated lamp")

    async def attributes(asked: AgentCall) -> Mapping[str, object]:
        (found,) = rows((await asked.query("get", {"id": row["id"]})).result)
        return {"request_state": found["state"]}

    async with opened(
        desk, signed_in(desk, "blake"), [final()], attributes=attributes
    ) as one:
        assert await turn(one[0]) == "final"
    for frame in described(desk):
        assert frame["attributes"] == {"request_state": "pending"}


async def test_an_operation_that_changes_data_is_refused_even_when_ignored(
    desk: LocalRuntime,
) -> None:
    async def submit(asked: AgentRequest | AgentCall) -> None:
        with pytest.raises(PermissionError, match="query_not_read_only"):
            await asked.query("submit", {"title": "Fabricated"})
        raised.append(asked)
        await asked.query("submit", {"title": "Fabricated"})

    async def authorize(request: AgentRequest) -> bool:
        if request.action == "dispatch":
            try:
                await submit(request)
            except PermissionError:
                return True
        return True

    async def attributes(asked: AgentCall) -> Mapping[str, object]:
        try:
            await submit(asked)
        except PermissionError:
            pass
        return {"area": "A-1"}

    raised: list[AgentRequest | AgentCall] = []
    script = [call("list", {}), final()]
    async with opened(
        desk,
        signed_in(desk, "blake"),
        script,
        authorize=authorize,
        attributes=attributes,
    ) as one:
        assert await turn(one[0]) == "final"
        told = one[1].requests[1].messages[-1].content
    assert {type(r) for r in raised} == {AgentRequest, AgentCall}
    assert told == "x.batten.policy_unavailable"
    assert frames(desk, "submit") == [] and frames(desk, "list") == []
    for frame in described(desk):
        assert frame["omitted"] == ["attributes"] and "attributes" not in frame


@asynccontextmanager
async def locked(local: LocalRuntime) -> AsyncGenerator[None]:
    """Every read of the desk's tables waits until this ends."""
    async with await psycopg.AsyncConnection.connect(
        local.tables.server.get_uri()
    ) as db:
        found = await db.execute(
            "SELECT format('%I.%I', schemaname, tablename) FROM pg_tables "
            "WHERE schemaname = 'approval_app'"
        )
        names = ", ".join([name for (name,) in await found.fetchall()])
        assert names
        await db.execute(cast(Any, f"LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE"))
        yield
        await db.rollback()


async def test_a_slow_query_ends_with_the_function_s_own_limit(
    desk: LocalRuntime,
) -> None:
    row = await submitted(desk, "Fabricated lamp")
    asked: list[str] = []

    async def authorize(request: AgentRequest) -> bool:
        if request.action == "call_tool":
            asked.append("authorize")
            await request.query("get", {"id": row["id"]})
        return True

    async def attributes(call: AgentCall) -> Mapping[str, object]:
        asked.append("attributes")
        await call.query("get", {"id": row["id"]})
        return {"area": "A-1"}

    config = replace(
        binding(),
        fact_timeout_seconds=0.5,
        execution_limits=ExecutionLimits(hook_timeout_seconds=1),
    )
    script = [call("list", {}), final()]
    async with opened(
        desk,
        signed_in(desk, "blake"),
        script,
        authorize=authorize,
        attributes=attributes,
        config=config,
    ) as one:
        async with locked(desk), asyncio.timeout(15):  # the host's own limit is 60 s
            await turn(one[0])
    assert set(asked) == {"authorize", "attributes"}
    # Refused, so the tool never ran as blake.
    assert {f["actor"] for f in frames(desk, "list")} == {"alex"}
    refused = [
        f["status"]
        for f in frames(desk, f"agent:authorization:{AGENT}")
        if "action=call_tool allowed=false" in f["status"]
    ]
    assert refused and "reason=policy_unavailable" in refused[0]
    assert all(f["omitted"] == ["attributes"] for f in described(desk))


@pytest.mark.parametrize("signed_out", [False, True])
async def test_attributes_asked_for_after_the_request_read_while_the_person_is_admitted(
    desk: LocalRuntime, signed_out: bool
) -> None:
    """The caller that started the turn has its answer, and has left, before the query runs."""
    row = await submitted(desk, "Fabricated lamp")
    asked, ended = asyncio.Event(), asyncio.Event()
    statuses: set[str] = set()

    async def attributes(call: AgentCall) -> Mapping[str, object]:
        asked.set()
        await ended.wait()
        found = await call.query("get", {"id": row["id"]})
        statuses.add(found.status)
        return {"request_state": rows(found.result)[0]["state"]}

    blake = signed_in(desk, "blake")
    async with opened(desk, blake, [final()], attributes=attributes) as one:
        session = await one[0].create(spec=AGENT)
        request = asyncio.create_task(one[0].send(session.id, "hello"))
        handle = await request
        await asked.wait()
        if signed_out:
            desk.identities.logout(blake.session)
        ended.set()
        if signed_out:  # and the policy no longer lets them read the turn
            with pytest.raises(ExecutionDenied, match="policy_denied"):
                await handle.result()
        else:
            await handle.result()
    assert statuses == {"denied" if signed_out else "succeeded"}
    if signed_out:
        # The turn ends at its next gate, before the model is called.
        assert frames(desk, "model:stream:assistant") == []
        turns = frames(desk, f"agent:turn:{AGENT}")
        assert [f["status"].split()[0] for f in turns] == ["turn_started", "turn_ended"]
        for frame in turns:
            assert frame["omitted"] == ["attributes"] and "attributes" not in frame
        return
    for frame in described(desk):
        assert frame["attributes"] == {"request_state": "pending"}


@pytest.mark.parametrize("signed_out", [False, True])
async def test_a_frame_described_after_its_turn_reads_while_the_person_is_admitted(
    desk: LocalRuntime, signed_out: bool
) -> None:
    """The frame that ends the turn is described in the background, after the turn."""
    row = await submitted(desk, "Fabricated lamp")
    over, model = asyncio.Event(), ScriptedModel([])

    async def attributes(call: AgentCall) -> Mapping[str, object]:
        if not model.requests:  # the turn waits for what is asked before its model call
            return {"request_state": "unread"}
        await over.wait()
        found = await call.query("get", {"id": row["id"]})
        return {"request_state": rows(found.result)[0]["state"]}

    blake = signed_in(desk, "blake")
    async with opened(desk, blake, [final()], attributes=attributes) as one:
        client, model = one
        assert await turn(client) == "final"
        if signed_out:
            desk.identities.logout(blake.session)
        over.set()
    ended = frames(desk, f"agent:turn:{AGENT}")[-1]
    assert "turn_ended" in ended["status"]
    if signed_out:
        assert ended["omitted"] == ["attributes"] and "attributes" not in ended
    else:
        assert ended["attributes"] == {"request_state": "pending"}
