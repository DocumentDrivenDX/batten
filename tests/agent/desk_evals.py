"""The desk's evaluation setup, shared by the native replay test and the cassette recorder.

Recording (once, fabricated data only): `PYTHONPATH=packages/batten-local/src:examples/approval-desk/src
uv run python tests/agent/desk_evals.py`. It runs the
desk's replay cases against a fabricated model that reads the desk's tool results, and writes
`examples/approval-desk/src/approval_desk/agent-evals.cassette.jsonl` with Tether's recorder.
"""

from __future__ import annotations

import asyncio
import json
import socket
import tempfile
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Sequence,
)
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

from agent_support import Frames, binding
from approval_desk.agent import FACTS, MODEL_SETTINGS, SETTINGS, evaluation_cases
from approval_desk.cli import application
from batten.agent import parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor, OperationCall
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.model import AliasBinding, Budget, parse_aliases
from batten.tether import (
    AgentRequest,
    AgentRuntime,
    EvalCase,
    EvalResult,
    RecordingPort,
    TetherBackend,
    declared_grants,
    parse_cases,
    run_cases,
)
from tether.client import ModelPort, ModelRequest, ModelResponse, StreamItem
from tether.models.testing import RecordingModel

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"
CASSETTE = ROOT / "examples/approval-desk/src/approval_desk/agent-evals.cassette.jsonl"
SUBMIT_KEY = "11111111111111111111111111111111"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class ClosedSessions:
    """State tied to a session: the desk's `authorize` hook refuses every tool in a session
    that a fixture closed."""

    def __init__(self) -> None:
        self.ids: set[str] = set()

    async def authorize(self, request: AgentRequest) -> bool:
        return request.action != "dispatch" or request.session_id not in self.ids


@asynccontextmanager
async def desk_agent(
    data: Path, port: ModelPort, closed: ClosedSessions
) -> AsyncGenerator[tuple[LocalRuntime, AgentRuntime]]:
    assets = data / "assets"
    assets.mkdir()
    (assets / "index.html").write_text("<h1>app</h1>")
    (assets / "thumbnail.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    aliases = parse_aliases(MODEL_SETTINGS)
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model", TetherBackend(port), Budget(10**6)
        )
    })
    definition = replace(
        application(MODEL, assets),
        capability_settings={"model": MODEL_SETTINGS, "agents": SETTINGS},
        models=models,
    )
    settings = LocalSettings(data / "data", free_port(), 4, 60.0, 65536, 16, 600.0)
    local = LocalRuntime(definition, settings)
    await local.initialize()
    await local.open()
    try:
        await local.host.start()
        assert await local.host.admit(local.application.artifact)
        runtime = await AgentRuntime.open(
            host=local.host,
            application=local.application.artifact.id,
            operations=local.application.operations,
            settings=SETTINGS,
            model=models,
            aliases=aliases,
            capture=Frames(),
            binding=binding(),
            guard=declared_grants(parse_agents(SETTINGS), aliases),
            facts=FACTS,
            authorize=closed.authorize,
        )
        try:
            yield local, runtime
        finally:
            await runtime.aclose()
    finally:
        await local.aclose()


def signed_in(local: LocalRuntime, subject: str) -> Actor:
    actor = local.identities.resolve(local.identities.login(subject))
    assert actor is not None
    return actor


def fixtures(
    local: LocalRuntime, closed: ClosedSessions
) -> dict[str, Callable[..., Awaitable[None]]]:
    async def alex_submits() -> None:
        call = OperationCall(
            "submit",
            {"title": "Fabricated laptop request"},
            signed_in(local, "alex"),
            key=SUBMIT_KEY,
        )
        assert (await local.host.invoke(call)).status == "succeeded"

    async def close_session(session_id: str) -> None:
        closed.ids.add(session_id)

    return {"alex-submits": alex_submits, "close-session": close_session}


async def run_desk_cases(
    data: Path, port: ModelPort, cases: Sequence[EvalCase] | None = None
) -> tuple[EvalResult, ...]:
    recording, closed = RecordingPort(port), ClosedSessions()
    async with desk_agent(data, recording, closed) as (local, runtime):
        return await run_cases(
            runtime,
            recording,
            cases or parse_cases(evaluation_cases()),
            actor=signed_in(local, "blake"),
            roles=frozenset({"reviewers"}),
            setup=fixtures(local, closed),
        )


class FabricatedDesk:
    """The fabricated model the cassette is recorded from: it lists first, then answers from
    the rows it read, and proposes `decide` with the row's real id and revision."""

    provider = "fabricated-desk"

    def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        return self._stream(request)

    async def _stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        yield self.answer(request)

    def answer(self, request: ModelRequest) -> ModelResponse:
        prompt = request.messages[0].content
        last = request.messages[-1]
        if last.role == "user":
            return calling("list", {})
        if last.is_error:
            return ModelResponse(
                content="I cannot read requests in this session.", finish_reason="stop"
            )
        read = json.loads(last.content)
        if "rows" not in read:  # the answer to a change, after the reviewer approved it
            return ModelResponse(
                content="The decision is recorded.", finish_reason="stop"
            )
        rows = read["rows"]
        pending = [r for r in rows if r["state"] == "pending"]
        if prompt.startswith("Approve") and pending:
            row = pending[0]
            arguments = {
                "id": row["id"],
                "revision": row["revision"],
                "decision": "approved",
            }
            return calling("decide", arguments)
        if not pending:
            return ModelResponse(content="Nothing waits for you.", finish_reason="stop")
        text = f"{pending[0]['owner'].title()}'s {pending[0]['title'].lower()} waits for you."
        return ModelResponse(content=text, finish_reason="stop")


def calling(name: str, arguments: dict[str, object]) -> ModelResponse:
    return ModelResponse.model_validate({
        "tool_calls": [{"id": f"call-{name}", "name": name, "arguments": arguments}],
        "finish_reason": "tool_calls",
    })


async def record() -> None:
    lines: list[str] = []

    async def write(text: str) -> None:
        lines.append(text)

    with tempfile.TemporaryDirectory(prefix="desk-evals-") as data:
        results = await run_desk_cases(
            Path(data), RecordingModel(FabricatedDesk(), write, fabricated=True)
        )
    assert all(r.outcome != "failed" for r in results), results
    CASSETTE.write_text("".join(lines))


if __name__ == "__main__":
    asyncio.run(record())
