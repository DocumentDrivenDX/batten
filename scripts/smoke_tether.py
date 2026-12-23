"""Run one in-memory agent turn on the Tether wheel installed without its `postgres` extra.

Usage: smoke_tether.py DIST_DIR

A fresh environment gets only the batten, storage and Tether-binding wheels and what they
require. The turn must work there, and no PostgreSQL driver may be installed.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

WHEELS = ("novirhyza_batten", "novirhyza_batten_storage", "novirhyza_batten_tether")
TURN = """
import asyncio
from importlib.util import find_spec

from batten.agent import parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor
from batten.model import AliasBinding, Budget, parse_aliases
from batten.tether import AgentBindingConfig, AgentRuntime, TetherBackend, declared_grants
from tether.client import ClientLimits, ModelExecutionLimits, ModelResponse
from tether.client.testing import fabricated_model_context, scripted_model

assert find_spec("psycopg") is None and find_spec("psycopg_pool") is None

AGENTS = {"agents": [{
    "id": "smoke", "version": "0.1.0", "title": "Smoke", "instructions": "Answer.",
    "alias": "assistant", "tools": [],
}]}


class Host:
    entitlements = None

    async def invoke_scoped(self, call):
        raise AssertionError("no tools are declared")

    async def still_admitted(self, actor):
        return True


class Observations:
    async def capture(self, *frame):
        pass


async def main():
    context = fabricated_model_context()
    config = context["context_config"]
    limits = {"assistant": next(iter(config.limits.values()))}
    aliases = parse_aliases({"aliases": [{"id": "assistant"}]})
    port = scripted_model([ModelResponse(content="Installed.", finish_reason="stop")])
    runtime = await AgentRuntime.open(
        host=Host(), application="smoke", operations=(), settings=AGENTS,
        model=ModelBindingConfig(
            {"assistant": AliasBinding("fabricated", TetherBackend(port), Budget(10**6))}
        ),
        aliases=aliases, capture=Observations(),
        binding=AgentBindingConfig(
            context=config.model_copy(update={"limits": limits}),
            estimator=context["estimator"],
            client_limits=ClientLimits(), model_limits=ModelExecutionLimits(),
        ),
        guard=declared_grants(parse_agents(AGENTS), aliases),
    )
    client = runtime.client(Actor("alex"))
    session = await client.create(spec="smoke")
    result = await (await client.send(session.id, "hello")).result()
    assert result.stop_reason == "final", result
    await runtime.aclose()
    print("tether wheel OK: an in-memory turn ran without the postgres extra")


asyncio.run(main())
"""


def main() -> None:
    dist = Path(sys.argv[1]).resolve()
    wheels = [str(next(dist.glob(f"{name}-*.whl"))) for name in WHEELS]
    with tempfile.TemporaryDirectory() as work:
        python = Path(work) / "venv/bin/python"
        subprocess.run(
            [sys.executable, "-m", "venv", str(Path(work) / "venv")], check=True
        )
        subprocess.run([str(python), "-m", "pip", "install", "-q", *wheels], check=True)
        script = Path(work) / "turn.py"
        script.write_text(TURN)
        subprocess.run([str(python), "-I", str(script)], cwd=work, check=True)


if __name__ == "__main__":
    main()
