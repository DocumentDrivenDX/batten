"""How many stored entries a turn may have for its result to be read (CONTRACT-033 Store)."""

from __future__ import annotations

import os
from dataclasses import replace

import pytest
from agent_support import (
    Desk,
    Frames,
    agent_runtime,
    agent_settings,
    agent_store,
    binding,
    desk_host,
)
from batten.tether import AgentBindingConfig, provision_agent_store
from pgsupport import LOGIN, PROVISIONER, PgServer, q
from test_session_scope import AGENT, ALEX, call, final
from tether.client import StoreError
from tether.models.testing import ScriptedModel


def reading(entries: int) -> AgentBindingConfig:
    given = binding()
    limits = given.client_limits.model_copy(update={"max_lookup_entries": entries})
    return replace(given, client_limits=limits)


@pytest.mark.parametrize("entries", [99, 10_001])
def test_a_limit_outside_its_range_is_refused_by_name(entries: int) -> None:
    with pytest.raises(
        ValueError, match=r"client_limits\.max_lookup_entries must be from 100 to 10000"
    ):
        reading(entries)
    assert reading(100) and reading(10_000)


async def test_a_store_that_reads_fewer_entries_is_refused_at_start() -> None:
    """Tether's in-memory store reads 1,000 and has no setting."""
    host = await desk_host(Desk(), Frames(), ["alex"])
    settings = agent_settings()
    with pytest.raises(ValueError, match="max_lookup_entries is 1001, more than"):
        async with agent_runtime(
            host, Frames(), ScriptedModel([]), settings, config=reading(1_001)
        ):
            pass


@pytest.mark.integration
async def test_a_turn_past_the_limit_is_kept_and_a_raised_limit_reads_it(
    pg_server: PgServer,
) -> None:
    database = "agent_" + os.urandom(4).hex()
    pg_server.execute(q(f"CREATE DATABASE {database}"))
    pg_server.execute(q(f"GRANT CREATE ON DATABASE {database} TO {PROVISIONER}"))
    await provision_agent_store(
        pg_server.conninfo(PROVISIONER, database), runtime_role=LOGIN
    )
    conninfo, desk, frames = pg_server.conninfo(LOGIN, database), Desk(), Frames()
    host = await desk_host(desk, frames, ["alex"])

    def turn(steps: int) -> ScriptedModel:
        return ScriptedModel([call("list", {}) for _ in range(steps)] + [final()])

    settings, small, raised = agent_settings(max_steps=20), reading(100), reading(2_000)
    async with (
        agent_store(conninfo, client_limits=small.client_limits) as store,
        agent_runtime(
            host, frames, turn(3), settings, storage=store.storage, config=small
        ) as runtime,
    ):
        client = runtime.client(ALEX)
        session = (await client.create(spec=AGENT)).id
        handle = await client.send(session, "hello")
        with pytest.raises(StoreError, match="lookup_limit"):
            await handle.result()
        assert len(desk.calls) == 3

    async with (
        agent_store(conninfo, client_limits=raised.client_limits) as store,
        agent_runtime(
            host, frames, turn(15), settings, storage=store.storage, config=raised
        ) as runtime,
    ):
        client = runtime.client(ALEX)
        kept = await client.turn_result(session, handle.turn_id)
        assert kept is not None and kept.stop_reason == "final"
        # More than the 1,000 entries a store reads without the setting.
        again = await (await client.send(session, "again")).result()
        assert again.stop_reason == "final" and len(desk.calls) == 18
        assert (await client.get(session)).summary.entry_count > 1_200

    async with agent_store(conninfo) as store:
        with pytest.raises(ValueError, match="max_lookup_entries is 2000, more than"):
            async with agent_runtime(
                host, frames, turn(0), settings, storage=store.storage, config=raised
            ):
                pass
