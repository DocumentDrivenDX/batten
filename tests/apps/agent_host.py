"""Serve the approval desk with its assistant for the browser scenarios (fabricated model).

`python tests/apps/agent_host.py <data> <port> <assets>`: initializes a fresh desk in `data`,
binds the assistant's alias to the fabricated desk model the evaluation cassette is recorded
from, mounts Tether's API at /apps/approval-desk/api/agent and prints the ready line."""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

from agent_support import Frames, binding
from approval_desk.agent import FACTS, MODEL_SETTINGS, SETTINGS
from approval_desk.cli import application
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.hosting.local import LocalRuntime, LocalSettings
from batten.model import AliasBinding, Budget
from batten.tether import AgentRuntime, HostAuthenticator, TetherBackend, mount_api
from desk_evals import FabricatedDesk
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"


async def main(data: Path, port: int, assets: Path) -> None:
    models = ModelBindingConfig({
        "assistant": AliasBinding(
            "fabricated-model", TetherBackend(FabricatedDesk()), Budget(10**6)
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
        capture=Frames(),
        binding=binding(),
        guard=local.capabilities.permissions.operation_guard,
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
    local.mount(mount_api(runtime, HostAuthenticator(resolve, roles), origin=origin))
    try:
        await local.serve()
    finally:
        await runtime.aclose()
        await local.aclose()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])))
