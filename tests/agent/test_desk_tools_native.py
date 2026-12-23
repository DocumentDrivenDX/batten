"""CONTRACT-032 on the real approval desk (PostgreSQL via pgserver, nightly and native CI)."""

from __future__ import annotations

import json
import re
import shutil
import socket
import uuid
from collections.abc import AsyncGenerator, Callable
from pathlib import Path

import pytest
from agent_support import TOOLS, agent_settings, client_host
from approval_desk.cli import application
from batten.agent import check_agents, parse_agents
from batten.contracts import Actor, OperationCall
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.tether import SessionRef, operation_tools, tether_actor
from pydantic import JsonValue
from tether.client import AgentSpec, ModelResponse, ToolCall, ToolContext
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def local_desk(where: Path) -> LocalRuntime:
    settings = LocalSettings(where / "data", free_port(), 4, 60.0, 16384, 16, 600.0)
    return LocalRuntime(application(MODEL, where / "assets"), settings)


async def installed_desk(base: Path) -> Path:
    """The desk's data and assets, installed once for a test run. Installing takes far longer
    than the tests do, so each one opens a copy."""
    installed, where = base / "installed-desk", base / "installing-desk"
    if not installed.exists():
        shutil.rmtree(where, ignore_errors=True)
        assets = where / "assets"
        assets.mkdir(parents=True)
        (assets / "index.html").write_text("<h1>app</h1>")
        (assets / "thumbnail.svg").write_text(
            "<svg xmlns='http://www.w3.org/2000/svg'/>"
        )
        await local_desk(where).initialize()
        where.rename(installed)
    return installed


@pytest.fixture
async def desk(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> AsyncGenerator[LocalRuntime]:
    installed = await installed_desk(tmp_path_factory.getbasetemp())
    shutil.copytree(installed, tmp_path, dirs_exist_ok=True)
    local = local_desk(tmp_path)
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        yield local
    finally:
        await local.aclose()


def signed_in(local: LocalRuntime, subject: str) -> Actor:
    actor = local.identities.resolve(local.identities.login(subject))
    assert actor is not None
    return actor


async def submitted(local: LocalRuntime, title: str) -> dict[str, str]:
    alex = signed_in(local, "alex")
    call = OperationCall("submit", {"title": title}, alex, key=uuid.uuid4().hex)
    assert (await local.host.invoke(call)).status == "succeeded"
    listed = await local.host.invoke(OperationCall("list", {}, alex))
    rows = listed.result["rows"]
    assert isinstance(rows, list)
    return next(r for r in rows if r["title"] == title)


async def retrieve(resource: str, fetch: Callable[[], object]) -> object:
    return fetch()


def proposal(name: str, arguments: dict[str, JsonValue], ident: str) -> ModelResponse:
    return ModelResponse(
        tool_calls=(ToolCall(id=ident, name=name, arguments=arguments),),
        finish_reason="tool_calls",
    )


async def test_desk_operations_admit_as_tools_with_their_declared_effects(
    desk: LocalRuntime,
) -> None:
    agents = parse_agents(agent_settings())
    check_agents(agents, desk.application.operations, {"assistant"})
    tools = {
        t.name: t
        for t in operation_tools(
            agents, desk.application.operations, desk.host, desk.application.artifact.id
        )
    }
    assert {n: t.effect for n, t in tools.items()} == {
        "list": "read_only",
        "get": "read_only",
        "decide": "effectful",
    }
    assert [t.input_model.model_json_schema() for t in tools.values()] == [
        e["schema"] for e in TOOLS
    ]


async def test_a_turn_reads_the_desk_as_the_signed_in_reviewer(
    desk: LocalRuntime,
) -> None:
    row = await submitted(desk, "Fabricated monitor request")
    tools = operation_tools(
        parse_agents(agent_settings()),
        desk.application.operations,
        desk.host,
        desk.application.artifact.id,
    )
    model = ScriptedModel([
        proposal("list", {}, "c1"),
        proposal("get", {"id": row["id"]}, "c2"),
        ModelResponse(content="One request waits.", finish_reason="stop"),
    ])
    spec = AgentSpec(
        id="desk-assistant",
        version="0.1.0",
        title="Approval desk assistant",
        instructions="Help with fabricated requests.",
        model="assistant",
        tools=("list", "get", "decide"),
    )
    async with client_host(model, [spec], tools) as tether:
        client = tether.client(tether_actor(signed_in(desk, "blake")))
        session = await client.create(spec="desk-assistant")
        result = await (await client.send(session.id, "What waits?")).result()
    assert result.stop_reason == "final"
    read = json.loads(model.requests[2].messages[-1].content)
    assert read["rows"][0]["title"] == "Fabricated monitor request"


async def test_a_denied_decide_is_typed_and_a_rerun_changes_the_row_once(
    desk: LocalRuntime,
) -> None:
    row = await submitted(desk, "Fabricated chair request")
    tools = {
        t.name: t
        for t in operation_tools(
            parse_agents(agent_settings()),
            desk.application.operations,
            desk.host,
            desk.application.artifact.id,
        )
    }
    decide = tools["decide"]
    args = decide.input_model.model_validate({
        "id": row["id"],
        "revision": row["revision"],
        "decision": "approved",
    })

    def context(actor: Actor, invocation: str) -> ToolContext:
        return ToolContext(
            actor=tether_actor(actor),
            invocation_id=invocation,
            capabilities={SessionRef: SessionRef("session-1")},
            retrieve=retrieve,
        )

    denied = await decide.run(context(signed_in(desk, "casey"), "i-casey"), args)
    assert denied.startswith("denied: ")
    reviewer = context(signed_in(desk, "blake"), "i-blake")
    first = await decide.run(reviewer, args)
    second = await decide.run(reviewer, args)
    assert json.loads(first)["durability"] == "committed"
    assert json.loads(second)["durability"] == "committed"
    blake = signed_in(desk, "blake")
    listed = await desk.host.invoke(OperationCall("get", {"id": row["id"]}, blake))
    rows = listed.result["rows"]
    assert isinstance(rows, list)
    assert rows[0]["state"] == "approved" and rows[0]["decided_by"] == "blake"
    audit = (desk.settings.data / "audit.jsonl").read_text()
    keys = re.findall(r"\"invocation\":\"([^\"]+)\"", audit)
    assert keys and all(re.fullmatch(r"[a-f0-9-]{32,36}", k) for k in keys)
