"""Child process for the agent store test: the approval desk on the local host, which keeps its
agent sessions in its own PostgreSQL cluster.

Arguments: data directory, port, assets, and `silent` for a model that never answers or
`answers` for one that does."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

from agent_support import binding
from approval_desk.agent import FACTS, MODEL_SETTINGS, SETTINGS
from approval_desk.cli import application
from batten.agent import parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.model import AliasBinding, Budget, parse_aliases
from batten.tether import (
    AgentRuntime,
    HostAuthenticator,
    TetherBackend,
    declared_grants,
    mount_api,
)
from starlette.requests import Request
from tether.client import ModelRequest, ModelResponse, StreamItem
from tether.models.testing import ScriptedModel

MODEL = (
    Path(__file__).resolve().parents[2]
    / "examples/approval-desk/model/approval.umf.json"
)
SCHEMA = "batten_agent"


class SilentModel:
    """A model that never answers, so that the turn still runs when the process is killed."""

    provider = "fabricated-silent"

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        print("turn running", flush=True)
        await asyncio.Event().wait()
        yield  # ty: ignore[invalid-yield]


async def main(data: str, port: str, assets: str, mode: str) -> None:
    aliases = parse_aliases(MODEL_SETTINGS)
    answer = ModelResponse(content="Nothing waits for you.", finish_reason="stop")
    model = SilentModel() if mode == "silent" else ScriptedModel([answer])
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model", TetherBackend(model), Budget(10**6)
        )
    })
    definition = replace(
        application(MODEL, Path(assets)),
        capability_settings={"model": MODEL_SETTINGS, "agents": SETTINGS},
        models=models,
        agent_schema=SCHEMA,
    )
    local = LocalRuntime(
        definition, LocalSettings(Path(data), int(port), 4, 60.0, 65536, 32, 3600.0)
    )
    await local.open()
    store = local.agent_store
    assert store is not None
    runtime = await AgentRuntime.open(
        host=local.host,
        application=local.application.artifact.id,
        operations=local.application.operations,
        settings=SETTINGS,
        model=models,
        aliases=aliases,
        capture=local.observations,
        binding=replace(binding(), storage=store.storage),
        guard=declared_grants(parse_agents(SETTINGS), aliases),
        facts=FACTS,
    )

    def person(request: Request) -> Actor | None:
        return local.identities.resolve(request.cookies.get("batten_local"))

    origin = f"http://127.0.0.1:{port}"
    local.mount(
        mount_api(runtime, HostAuthenticator(person), origin=origin, store=store)
    )
    try:
        await local.serve()
    finally:
        await runtime.aclose()
        await local.aclose()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:5]))
