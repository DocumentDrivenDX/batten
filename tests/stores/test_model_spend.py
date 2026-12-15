"""One model budget for every instance of a host, kept across restarts (CONTRACT-024)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from batten.model import Budget
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.model import PostgresSpend
from pgsupport import SCHEMA, q

pytestmark = pytest.mark.integration
NOW = datetime(2026, 1, 5, 12, tzinfo=UTC)
HOUR = Budget(100, 3600.0)
Make = Callable[..., PostgresSpend]


@pytest.fixture
async def make(store_database: str) -> AsyncGenerator[Make]:
    """Each call is another instance: its own pool on the same database."""
    sources: list[ConnectionSource] = []

    def build(scope: str = "test.app", **options: Any) -> PostgresSpend:
        source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
        sources.append(source)
        return PostgresSpend(source, scope, **options)

    yield build
    for source in sources:
        await source.aclose()


async def rows(spend: PostgresSpend) -> list[tuple[Any, ...]]:
    async def work(cur: Any) -> list[tuple[Any, ...]]:
        await cur.execute(
            q(f"SELECT scope, alias, tokens FROM {SCHEMA}.model_spend ORDER BY tokens")
        )
        return await cur.fetchall()

    return await spend._source.run(work)


async def test_what_one_instance_spent_counts_on_the_next(make: Make) -> None:
    first = make()
    held = await first.reserve("chat", 60, HOUR)
    assert held is not None
    await first.settle("chat", held, 75)
    second = make()  # a restart, or another instance
    assert await second.reserve("chat", 26, HOUR) is None
    assert await second.reserve("chat", 25, HOUR) is not None
    assert await rows(second) == [("test.app", "chat", 25), ("test.app", "chat", 75)]


async def test_calls_at_once_on_two_instances_cannot_pass_the_budget(
    make: Make,
) -> None:
    instances = [make(), make()]
    held = await asyncio.gather(
        *(instances[n % 2].reserve("chat", 10, HOUR) for n in range(30))
    )
    assert sum(h is not None for h in held) == 10
    assert sum(r[2] for r in await rows(instances[0])) == 100


async def test_settling_at_zero_gives_the_estimate_back(make: Make) -> None:
    spend = make()
    held = await spend.reserve("chat", 100, HOUR)
    assert held is not None and await spend.reserve("chat", 1, HOUR) is None
    await spend.settle("chat", held, 0)
    assert await rows(spend) == []
    assert await spend.reserve("chat", 100, HOUR) is not None


async def test_the_window_passes_and_its_rows_go(make: Make) -> None:
    clock = {"now": NOW}
    spend = make(clock=lambda: clock["now"])
    lost = await spend.reserve("chat", 100, HOUR)  # the host stopped before it settled
    assert lost is not None
    clock["now"] += timedelta(seconds=3599)
    assert await spend.reserve("chat", 1, HOUR) is None
    clock["now"] += timedelta(seconds=1)
    assert await spend.reserve("chat", 40, HOUR) is not None
    await spend.settle("chat", lost, 90)  # too late: it brings nothing back
    assert await rows(spend) == [("test.app", "chat", 40)]


async def test_aliases_and_applications_have_budgets_of_their_own(make: Make) -> None:
    mine, other = make(), make("other.app")
    assert await mine.reserve("chat", 100, HOUR) is not None
    assert await mine.reserve("draft", 100, HOUR) is not None
    assert await other.reserve("chat", 100, HOUR) is not None
    assert await mine.reserve("chat", 1, HOUR) is None
