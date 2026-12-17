"""The order in which `LocalRuntime.aclose` ends an agent turn and closes what it uses: the turn
first, then the agent store, then the PostgreSQL that holds it."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import nullcontext
from pathlib import Path

import pytest
from agent_support import Desk, Frames, agent_runtime, agent_settings, desk_host
from batten.hosting.local import LocalRuntime
from batten.tether import HostAuthenticator, mount_api
from pgserver.utils import PostmasterInfo
from test_local_agent_store import desk
from test_session_scope import AGENT, ALEX
from tether.client import ModelRequest, StreamItem
from tether.client.postgres import PostgresResources
from tether.models.testing import ScriptedModel

pytestmark = pytest.mark.integration


class SilentModel:
    """A model that never answers, so that the turn still runs when the host closes."""

    provider = "fabricated-silent"

    def __init__(self) -> None:
        self.running = asyncio.Event()

    async def stream(self, request: ModelRequest) -> AsyncIterator[StreamItem]:
        self.running.set()
        await asyncio.Event().wait()
        yield  # ty: ignore[invalid-yield]


def watched(
    local: LocalRuntime, store: PostgresResources, patch: pytest.MonkeyPatch
) -> list[str]:
    """What was closed, in order. The agent store must be closed before PostgreSQL stops."""
    closed: list[str] = []
    tables, observations = local.tables.aclose, local.observations.aclose

    async def close_tables() -> None:
        with pytest.raises(RuntimeError, match="postgres_resources_closed"):
            _ = store.storage
        await tables()
        closed.append("tables")

    async def close_observations() -> None:
        await observations()
        closed.append("observations")

    patch.setattr(local.tables, "aclose", close_tables)
    patch.setattr(local.observations, "aclose", close_observations)
    return closed


async def stop_reason(path: Path, session: str, turn: str) -> str | None:
    """What a host that starts again finds of the turn."""
    local = desk(path)
    await local.open()
    try:
        assert local.agent_store is not None
        frames = Frames()
        async with agent_runtime(
            await desk_host(Desk(), frames, ["alex"]),
            frames,
            ScriptedModel([]),
            agent_settings(),
            storage=local.agent_store.storage,
        ) as runtime:
            kept = await runtime.client(ALEX).turn_result(session, turn)
            return None if kept is None else kept.stop_reason
    finally:
        await local.aclose()


@pytest.mark.parametrize("drain_fails", [False, True])
async def test_a_close_records_the_turn_then_closes_its_store_then_postgresql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drain_fails: bool
) -> None:
    """Also when a mount's drain raises: the rest is closed, and the caller gets the error."""
    await desk(tmp_path).initialize()
    local, model, frames = desk(tmp_path), SilentModel(), Frames()
    await local.open()
    store = local.agent_store
    assert store is not None
    closed = watched(local, store, monkeypatch)

    async def failing() -> None:
        raise RuntimeError("fabricated drain failure")

    async with agent_runtime(
        await desk_host(Desk(), frames, ["alex"]),
        frames,
        model,
        agent_settings(),
        storage=store.storage,
    ) as runtime:
        origin = f"http://127.0.0.1:{local.settings.port}"
        api = mount_api(
            runtime, HostAuthenticator(lambda _: ALEX), origin=origin, store=store
        )
        local.mount(api, drain=runtime.aclose)
        if drain_fails:
            local.mount(drain=failing)
        client = runtime.client(ALEX)
        session = (await client.create(spec=AGENT)).id
        turn = (await client.send(session, "hello")).turn_id
        await model.running.wait()
        expected = (
            pytest.raises(RuntimeError, match="fabricated drain failure")
            if drain_fails
            else nullcontext()
        )
        with expected:
            await local.aclose()
    assert closed == ["tables", "observations"]
    assert await stop_reason(tmp_path, session, turn) == "cancelled"


async def test_an_open_that_fails_after_the_store_is_open_closes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await desk(tmp_path).initialize()
    local = desk(tmp_path)
    closed: list[list[str]] = []

    class Failing:
        async def prepare(self) -> None:
            assert local.agent_store is not None
            closed.append(watched(local, local.agent_store, monkeypatch))
            raise RuntimeError("fabricated storage failure")

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(local, "_storage_providers", lambda: (Failing(),))
    with pytest.raises(RuntimeError, match="fabricated storage failure"):
        await local.open()
    assert closed == [["tables", "observations"]]


@pytest.mark.parametrize("stop", [asyncio.CancelledError, KeyboardInterrupt])
async def test_a_stop_during_the_drain_still_closes_the_store_and_postgresql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: type[BaseException]
) -> None:
    """Ctrl-C while the host drains. The caller gets it after PostgreSQL has stopped."""
    await desk(tmp_path).initialize()
    local, draining = desk(tmp_path), asyncio.Event()
    await local.open()
    assert local.agent_store is not None
    closed = watched(local, local.agent_store, monkeypatch)

    async def drain() -> None:
        draining.set()
        if stop is KeyboardInterrupt:
            raise KeyboardInterrupt
        await asyncio.Event().wait()

    local.mount(drain=drain)
    if stop is KeyboardInterrupt:
        with pytest.raises(KeyboardInterrupt):
            await local.aclose()
    else:
        closing = asyncio.create_task(local.aclose())
        await draining.wait()
        closing.cancel()
        await asyncio.wait({closing})
        assert closing.cancelled()
    assert closed == ["tables", "observations"]
    server = PostmasterInfo.read_from_pgdata(tmp_path / "data/pgdata")
    assert server is None or not server.is_running()
