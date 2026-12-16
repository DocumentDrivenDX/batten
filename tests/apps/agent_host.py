"""Serve the approval desk with its assistant for the browser scenarios (fabricated model).

`python tests/apps/agent_host.py <data> <port> <assets>`: initializes a fresh desk in `data`,
binds the assistant's alias to the fabricated desk model the evaluation cassette is recorded
from, mounts Tether's API at /apps/approval-desk/api/agent and prints the ready line."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

from agent_support import Frames, binding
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
from desk_evals import FabricatedDesk
from starlette.requests import Request
from tether.client import ModelRequest, ModelResponse, StreamItem, TextDelta
from tether.models.testing.scripted import observe_fixture, prepare_fixture

ROOT = Path(__file__).resolve().parents[2]


# Characters outside the basic plane before later words: Tether's offsets count code points.
GREETING = "\U0001f44b Hello \U0001f468\u200d\U0001f4bb reviewer."


class StreamingDesk(FabricatedDesk):
    """The fabricated desk model, streaming each answer word by word, slowly enough that the
    page shows provisional text before the turn completes."""

    def answer(self, request: ModelRequest) -> ModelResponse:
        if request.messages[-1].content == "Say hello.":
            return ModelResponse(content=GREETING, finish_reason="stop")
        return super().answer(request)

    async def _stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        response = self.answer(request)
        identity = await prepare_fixture(request)
        for index, word in enumerate(response.content.split()):
            yield TextDelta(text=word if index == 0 else " " + word, identity=identity)
            await asyncio.sleep(0.3)
        await observe_fixture(request, identity, response, self.provider)
        yield response


MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"


async def main(data: Path, port: int, assets: Path) -> None:
    aliases = parse_aliases(MODEL_SETTINGS)
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model", TetherBackend(StreamingDesk()), Budget(10**6)
        )
    })
    definition = replace(
        application(MODEL, assets),
        capability_settings={"model": MODEL_SETTINGS, "agents": SETTINGS},
        models=models,
    )
    local = LocalRuntime(
        definition, LocalSettings(data, port, 4, 60.0, 65536, 32, 3600.0)
    )
    await local.initialize()
    await local.open()
    runtime = await AgentRuntime.open(
        host=local.host,
        application=local.application.artifact.id,
        operations=local.application.operations,
        settings=SETTINGS,
        model=models,
        aliases=aliases,
        capture=Frames(),
        binding=binding(),
        guard=local.capabilities.permissions.operation_guard
        or declared_grants(parse_agents(SETTINGS), aliases),
        facts=FACTS,
    )
    identities, memberships = local.identities, local.application.memberships

    def resolve(request: Request) -> Actor | None:
        return identities.resolve(request.cookies.get("batten_local"))

    def roles(actor: Actor) -> frozenset[str]:
        return frozenset(
            g for g, people in memberships.items() if actor.subject in people
        )

    origin = f"http://127.0.0.1:{port}"
    api = mount_api(runtime, HostAuthenticator(resolve, roles), origin=origin)
    local.mount(api, drain=runtime.aclose)
    try:
        await local.serve()
    finally:
        try:
            await runtime.aclose()
        finally:
            await local.aclose()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])))
