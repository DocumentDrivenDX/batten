"""Child process for the shutdown test: the approval desk on the local host with the agent API,
a realtime channel and a route whose stream never ends.

Arguments: data directory, port, assets, agent store conninfo, agent schema, `drained` to hand
the host the agent runtime's close or `undrained` for a caller that does not, and the seconds
the model takes to stop once it is cancelled. `lose` as the last one refuses the audit record
of the turn's end."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

from agent_support import binding, postgres_storage, unhurried
from approval_desk.agent import FACTS, MODEL_SETTINGS, SETTINGS
from approval_desk.cli import application
from batten.agent import parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.hosting.local._observations import LocalObservations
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

    def __init__(self, stopping: float) -> None:
        self._stopping = stopping

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        print("turn running", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            await unhurried(asyncio.sleep(self._stopping))
        yield  # ty: ignore[invalid-yield]


class Refusing:
    """The host's observations, which refuse the record of a turn's end."""

    def __init__(self, inner: LocalObservations) -> None:
        self._inner = inner

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if status.startswith("turn_ended"):
            raise RuntimeError("required capture unavailable")
        await self._inner.capture(actor, operation, invocation, status, mutation)


async def unowned(_request: Request) -> StreamingResponse:
    async def endless() -> AsyncIterator[bytes]:
        yield b": open\n\n"
        await asyncio.Event().wait()

    return StreamingResponse(endless(), media_type="text/event-stream")


async def main(
    data: str,
    port: str,
    assets: str,
    conninfo: str,
    schema: str,
    mode: str,
    stopping: str,
    lose: str = "",
) -> None:
    aliases = parse_aliases(MODEL_SETTINGS)
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model",
            TetherBackend(SilentModel(float(stopping))),
            Budget(10**6),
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
    config = binding()
    if float(stopping):  # the close must outlast Tether's own limit
        limits = config.client_limits.model_copy(
            update={"shutdown_timeout_seconds": 0.1}
        )
        config = replace(config, client_limits=limits, settle_timeout_seconds=60)
    async with postgres_storage(conninfo, schema, lease_seconds=30) as store:
        runtime = await AgentRuntime.open(
            host=local.host,
            application=local.application.artifact.id,
            operations=local.application.operations,
            settings=SETTINGS,
            model=models,
            aliases=aliases,
            capture=Refusing(local.observations) if lose else local.observations,
            binding=replace(config, storage=store.storage),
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
            try:
                await runtime.aclose()
            finally:
                await local.aclose()
                print("local closed", flush=True)
    print("closed", flush=True)


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:9]))
