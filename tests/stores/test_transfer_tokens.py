"""Transfer tokens on PostgreSQL: any instance honours one, once (CONTRACT-012)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from batten.asgi import TransferLimits, TransferTicket
from batten.contracts import Actor, ArtifactRef
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.transfers import PostgresTransferTokens
from batten.storage import StorageError
from pgsupport import SCHEMA, q

pytestmark = pytest.mark.integration
NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
SAM = Actor("user:sam@example.org", "1@2")
UPLOAD = TransferTicket(
    SAM, ArtifactRef("test.app", "d1"), "attach", "req", "files", "k", "text/csv", 5
)
DOWNLOAD = replace(UPLOAD, operation="fetch", size_bytes=None, disposition="attachment")
ASSIGNED = replace(UPLOAD, key="new/0a1b", assigned_key=True)
LIMITS = TransferLimits()
Make = Callable[..., PostgresTransferTokens]


@pytest.fixture
async def make(store_database: str) -> AsyncGenerator[Make]:
    """Each call is another instance: its own pool on the same database."""
    sources: list[ConnectionSource] = []

    def build(application: str = "test.app", **options: Any) -> PostgresTransferTokens:
        source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
        sources.append(source)
        return PostgresTransferTokens(source, application, **options)

    yield build
    for source in sources:
        await source.aclose()


async def rows(tokens: PostgresTransferTokens) -> list[tuple[Any, ...]]:
    async def work(cur: Any) -> list[tuple[Any, ...]]:
        await cur.execute(q(f"SELECT * FROM {SCHEMA}.transfer_tokens"))
        return await cur.fetchall()

    return await tokens._source.run(work)


async def test_another_instance_gets_the_whole_ticket_and_the_token_is_spent(
    make: Make,
) -> None:
    first, second = make(), make()
    for ticket in (UPLOAD, DOWNLOAD, ASSIGNED):
        assert await first.add("tok", ticket, LIMITS)
        assert b"tok" not in repr(await rows(first)).encode()  # only its hash is kept
        assert await make("other.app").take("tok") is None
        assert await second.take("tok") == ticket
        assert await first.take("tok") is None and await second.take("tok") is None
    assert await rows(first) == []


async def test_instances_asked_at_once_give_the_ticket_to_one(make: Make) -> None:
    instances = [make(), make(), make()]
    for n in range(10):
        assert await instances[0].add(f"tok-{n}", UPLOAD, LIMITS)
        found = await asyncio.gather(*(i.take(f"tok-{n}") for i in instances * 2))
        assert [t for t in found if t is not None] == [UPLOAD]


async def test_an_expired_token_is_not_honoured_and_its_row_goes(make: Make) -> None:
    clock = {"now": NOW}
    tokens = make(clock=lambda: clock["now"])
    for name in ("a", "b"):
        assert await tokens.add(name, UPLOAD, LIMITS)
    clock["now"] = NOW + timedelta(seconds=60)
    assert await tokens.take("a") is None
    assert await tokens.add("c", UPLOAD, LIMITS)
    assert len(await rows(tokens)) == 1


async def test_every_instance_counts_against_the_same_limits(make: Make) -> None:
    instances = [make(), make()]
    limits = TransferLimits(max_pending=6, max_pending_per_person=4)

    async def add(who: Actor, n: int) -> bool:
        ticket = replace(UPLOAD, actor=who)
        return await instances[n % 2].add(f"{who.subject}-{n}", ticket, limits)

    assert sum(await asyncio.gather(*(add(SAM, n) for n in range(12)))) == 4
    kim = Actor("user:kim@example.org", "3@4")
    assert sum(await asyncio.gather(*(add(kim, n) for n in range(12)))) == 2


async def test_a_database_failure_is_a_storage_refusal_with_no_native_text(
    make: Make,
) -> None:
    tokens = make()
    assert await tokens.add("tok", UPLOAD, LIMITS)
    with pytest.raises(StorageError) as refused:
        await tokens.add("tok", UPLOAD, LIMITS)  # the same key twice
    assert (refused.value.code, refused.value.__cause__) == ("unavailable", None)
