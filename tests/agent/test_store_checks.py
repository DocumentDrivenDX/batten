"""When the agent store's pool asks the server whether a connection is alive (CONTRACT-033
Store)."""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import psycopg
import pytest
from batten.tether import _store, agent_store
from pgsupport import PgServer, q
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_turn_entries import provisioned
from tether.client import Actor, CommitUnknown
from tether.client.postgres import StorageLimits

pytestmark = pytest.mark.integration
ANA = Actor(id="ana")
END = "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = 'batten.agent'"


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every statement sent to the store. The pool's check is the empty one."""
    sent: list[str] = []
    execute = psycopg.AsyncCursor.execute

    async def recorded(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        sent.append(query if isinstance(query, str) else query.as_string(None))
        return await execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.AsyncCursor, "execute", recorded)
    return sent


async def test_a_busy_connection_is_not_asked_again(
    pg_server: PgServer, asked: list[str]
) -> None:
    async with agent_store(await provisioned(pg_server), pool_size=1) as store:
        asked.clear()
        for _ in range(5):
            assert await store.recover_owner(ANA) == ()
        assert len(asked) > 5 and asked.count("") == 0


async def test_an_idle_connection_is_asked_each_time(
    pg_server: PgServer, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_store, "CHECK_IDLE_S", 0.2)
    async with agent_store(await provisioned(pg_server), pool_size=1) as store:
        for _ in range(2):
            await store.recover_owner(ANA)
            await asyncio.sleep(0.3)
            asked.clear()
            assert await store.recover_owner(ANA) == ()
            assert asked[0] == "" and asked.count("") == 1


@pytest.mark.parametrize("idle", [0.0, 60.0], ids=["idle", "busy"])
async def test_a_connection_the_server_ended_is_replaced(
    pg_server: PgServer,
    asked: list[str],
    monkeypatch: pytest.MonkeyPatch,
    idle: float,
) -> None:
    monkeypatch.setattr(_store, "CHECK_IDLE_S", idle)
    async with agent_store(await provisioned(pg_server), pool_size=1) as store:
        await store.recover_owner(ANA)
        pg_server.execute(q(END))
        await asyncio.sleep(0.2)
        asked.clear()
        assert await store.recover_owner(ANA) == ()
        assert asked[0] == ""


class Relay:
    """Passes connections on to the server, until `lose` makes the peer of those that exist
    vanish: their sockets stay open, show nothing, and nobody reads what is sent. With `answers`,
    the next thing sent on one finds that the peer is gone, as after a restart."""

    def __init__(self, server: str) -> None:
        self.server, self.opened, self.lost = server, 0, 0
        self.answers = False
        self.writers: list[asyncio.StreamWriter] = []

    def lose(self, *, answers: bool) -> None:
        self.lost, self.answers = self.opened, answers

    async def serve(self, up: asyncio.StreamReader, down: asyncio.StreamWriter) -> None:
        self.opened += 1
        number = self.opened
        answer, ask = await asyncio.open_unix_connection(self.server)
        self.writers += [down, ask]
        await asyncio.gather(
            self._pass(number, up, ask, down), self._pass(number, answer, down, down)
        )

    async def _pass(
        self,
        number: int,
        source: asyncio.StreamReader,
        sink: asyncio.StreamWriter,
        client: asyncio.StreamWriter,
    ) -> None:
        while data := await source.read(65_536):
            if number > self.lost:
                sink.write(data)
            elif self.answers:
                client.close()


@asynccontextmanager
async def relayed(conninfo: str) -> AsyncGenerator[tuple[Relay, str]]:
    target = conninfo_to_dict(conninfo)
    name = f".s.PGSQL.{target.get('port', '5432')}"
    relay = Relay(f"{target['host']}/{name}")
    with tempfile.TemporaryDirectory(prefix="batten-relay-") as directory:
        server = await asyncio.start_unix_server(relay.serve, f"{directory}/{name}")
        try:
            yield relay, make_conninfo(conninfo, host=directory)
        finally:
            server.close()


async def test_a_vanished_peer_fails_one_call_and_the_next_recovers(
    pg_server: PgServer, asked: list[str]
) -> None:
    """Within the limit the local socket shows nothing, so the call that takes the connection
    finds out."""
    conninfo = await provisioned(pg_server)
    async with (
        relayed(conninfo) as (relay, through),
        agent_store(through, pool_size=1) as store,
    ):
        await store.recover_owner(ANA)
        relay.lose(answers=True)
        asked.clear()
        with pytest.raises(CommitUnknown, match="^database_commit_unknown$"):
            await store.recover_owner(ANA)
        assert "" not in asked
        assert await store.recover_owner(ANA) == ()
        assert relay.opened == 2


@pytest.mark.parametrize("idle", [0.0, 60.0], ids=["asked", "not asked"])
async def test_a_silent_peer_holds_one_connection_until_it_is_closed(
    pg_server: PgServer, monkeypatch: pytest.MonkeyPatch, idle: float
) -> None:
    """A peer that never answers costs a call Tether's `io_seconds`, whether the pool asks it
    first or not. The next call takes another connection."""
    monkeypatch.setattr(_store, "CHECK_IDLE_S", idle)
    conninfo, limits = await provisioned(pg_server), StorageLimits(io_seconds=1)
    async with (
        relayed(conninfo) as (relay, through),
        agent_store(through, pool_size=2, limits=limits) as store,
    ):
        await store.recover_owner(ANA)
        relay.lose(answers=False)
        with pytest.raises(CommitUnknown, match="^database_commit_unknown$"):
            await store.recover_owner(ANA)
        assert await store.recover_owner(ANA) == ()
        assert relay.opened == 2
        for writer in relay.writers[:2]:  # what the operating system does in the end
            writer.close()
