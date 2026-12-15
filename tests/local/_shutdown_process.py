"""Child process for the shutdown test: the approval desk on the local host with the agent API,
a realtime channel and a route whose stream never ends.

Arguments: data directory, port, assets, agent store conninfo, agent schema, and `drained` to
hand the host the agent runtime's close, or `undrained` for a caller that does not."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

from agent_support import Frames, binding, postgres_storage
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
from starlette.responses import StreamingResponse
from starlette.routing import Route
from tether.client import ModelRequest, StreamItem

MODEL = (
    Path(__file__).resolve().parents[2]
    / "examples/approval-desk/model/approval.umf.json"
)
REALTIME = {"channels": [{"id": "requests", "payload": "request-event"}]}


class SilentModel:
    """A model that never answers, so that the turn still runs when the signal arrives."""

    provider = "fabricated-silent"

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        print("turn running", flush=True)
        await asyncio.Event().wait()
        yield  # ty: ignore[invalid-yield]


async def unowned(_request: Request) -> StreamingResponse:
    async def endless() -> AsyncIterator[bytes]:
        yield b": open\n\n"
        await asyncio.Event().wait()

    return StreamingResponse(endless(), media_type="text/event-stream")


async def main(
    data: str, port: str, assets: str, conninfo: str, schema: str, mode: str
) -> None:
    aliases = parse_aliases(MODEL_SETTINGS)
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model", TetherBackend(SilentModel()), Budget(10**6)
        )
    })
    definition = replace(
        application(MODEL, Path(assets)),
        capability_settings={
            "model": MODEL_SETTINGS,
            "agents": SETTINGS,
            "realtime": REALTIME,
        },
        models=models,
    )
    local = LocalRuntime(
        definition, LocalSettings(Path(data), int(port), 4, 60.0, 65536, 32, 3600.0)
    )
    await local.initialize()
    await local.open()
    async with postgres_storage(conninfo, schema, lease_seconds=30) as store:
        runtime = await AgentRuntime.open(
            host=local.host,
            application=local.application.artifact.id,
            operations=local.application.operations,
            settings=SETTINGS,
            model=models,
            aliases=aliases,
            capture=Frames(),
            binding=replace(binding(), storage=store.storage),
            guard=declared_grants(parse_agents(SETTINGS), aliases),
            facts=FACTS,
        )

        def person(request: Request) -> Actor | None:
            return local.identities.resolve(request.cookies.get("batten_local"))

        agent = mount_api(
            runtime, HostAuthenticator(person), origin=f"http://127.0.0.1:{port}"
        )
        local.mount(Route("/api/unowned", unowned))
        if mode == "drained":
            local.mount(agent, drain=runtime.aclose)
        else:
            local.mount(agent)
        try:
            await local.serve()
        finally:
            await runtime.aclose()
            await local.aclose()
    print("closed", flush=True)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:7]))
