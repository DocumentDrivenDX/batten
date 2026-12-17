"""When the agent store's pool asks the server whether a connection is alive (CONTRACT-033
Store)."""

from __future__ import annotations

import asyncio
from typing import Any

import psycopg
import pytest
from batten.tether import _store, agent_store
from pgsupport import PgServer, q
from test_turn_entries import provisioned
from tether.client import Actor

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
