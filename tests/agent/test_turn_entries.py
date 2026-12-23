"""How many stored entries a turn may have for its result to be read (CONTRACT-033 Store)."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import cast

import psycopg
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
from batten.agent import parse_agents
from batten.tether import AgentBindingConfig, provision_agent_store
from batten.tether._store import TURN_ENTRIES, turn_entries
from pgsupport import LOGIN, PROVISIONER, PgServer, q
from test_session_scope import AGENT, ALEX, call, final
from tether.client import ClientLimits, StoreError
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


async def provisioned(server: PgServer) -> str:
    """A new agent store, as the runtime role opens it."""
    database = "agent_" + os.urandom(4).hex()
    server.execute(q(f"CREATE DATABASE {database}"))
    server.execute(q(f"GRANT CREATE ON DATABASE {database} TO {PROVISIONER}"))
    await provision_agent_store(
        server.conninfo(PROVISIONER, database), runtime_role=LOGIN
    )
    return server.conninfo(LOGIN, database)


def turn(steps: int, calls: int = 1) -> ScriptedModel:
    """`steps` steps that each call `list` `calls` times, then an answer."""
    step = call("list", {})
    many = tuple(
        c.model_copy(update={"id": f"c{i}"})
        for i, c in enumerate(step.tool_calls * calls)
    )
    return ScriptedModel(
        [step.model_copy(update={"tool_calls": many})] * steps + [final()]
    )


@pytest.mark.integration
async def test_the_longest_default_turn_reads_back_under_the_default_limits(
    pg_server: PgServer,
) -> None:
    """Ties the default `max_steps` to the default `max_lookup_entries` and `max_read_bytes`:
    a call of one tool in every step but the last, which answers."""
    conninfo, desk, frames = await provisioned(pg_server), Desk(), Frames()
    settings = agent_settings()
    (agent,) = cast(list[dict[str, object]], settings["agents"])
    del agent["max_steps"]
    (declared,) = parse_agents(settings)
    limits = ClientLimits()
    host = await desk_host(desk, frames, ["alex"])
    async with (
        agent_store(conninfo, client_limits=limits) as store,
        agent_runtime(
            host,
            frames,
            turn(declared.max_steps - 1),
            settings,
            storage=store.storage,
            config=replace(binding(), client_limits=limits),
        ) as runtime,
    ):
        client = runtime.client(ALEX)
        session = (await client.create(spec=AGENT)).id
        handle = await client.send(session, "hello")
        assert (await handle.result()).stop_reason == "final"
        kept = await client.turn_result(session, handle.turn_id)
        assert kept is not None and kept.stop_reason == "final"
    assert len(desk.calls) == declared.max_steps - 1
    with psycopg.connect(conninfo) as db:
        row = db.execute(
            "SELECT count(*), sum(octet_length(envelope)) FROM batten_agent.entries"
        ).fetchone()
    assert row is not None
    entries, size = int(row[0]), int(row[1])
    # The turn fits both default limits. Since Tether 0.4.1 its entries are fewer and larger, so
    # TURN_ENTRIES of them would pass `max_read_bytes` first.
    assert entries <= TURN_ENTRIES and size < limits.max_read_bytes


def test_a_limit_the_operator_sets_is_kept() -> None:
    assert turn_entries(None) == turn_entries(ClientLimits()) == TURN_ENTRIES
    assert turn_entries(ClientLimits(max_lookup_entries=1_000)) == 1_000


@pytest.mark.integration
async def test_a_turn_past_the_limit_is_kept_and_a_raised_limit_reads_it(
    pg_server: PgServer,
) -> None:
    conninfo, desk, frames = await provisioned(pg_server), Desk(), Frames()
    host = await desk_host(desk, frames, ["alex"])
    settings, small, raised = agent_settings(max_steps=20), reading(100), reading(3_000)
    async with (
        agent_store(conninfo, client_limits=small.client_limits) as store,
        agent_runtime(
            host, frames, turn(4), settings, storage=store.storage, config=small
        ) as runtime,
    ):
        client = runtime.client(ALEX)
        session = (await client.create(spec=AGENT)).id
        handle = await client.send(session, "hello")
        with pytest.raises(StoreError, match="lookup_limit"):
            await handle.result()
        assert len(desk.calls) == 4

    async with (
        agent_store(conninfo, client_limits=raised.client_limits) as store,
        agent_runtime(
            host, frames, turn(15), settings, storage=store.storage, config=raised
        ) as runtime,
    ):
        client = runtime.client(ALEX)
        kept = await client.turn_result(session, handle.turn_id)
        assert kept is not None and kept.stop_reason == "final"
        again = await (await client.send(session, "again")).result()
        assert again.stop_reason == "final" and len(desk.calls) == 19
        assert (await client.get(session)).summary.entry_count > 400

    async with agent_store(conninfo) as store:
        with pytest.raises(ValueError, match="max_lookup_entries is 3000, more than"):
            async with agent_runtime(
                host, frames, turn(0), settings, storage=store.storage, config=raised
            ):
                pass
