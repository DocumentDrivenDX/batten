"""One `make_store` fixture for the messaging tests: the same cases run on SQLite and, in
the integration tier, on PostgreSQL through the store family."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from pathlib import Path

import pytest
from batten.messaging import Store, parse_requirements
from batten.messaging.sqlite import SqliteMessageStore
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.messaging import PostgresMessageStore
from pgsupport import COMPONENTS, SCHEMA

REQUIREMENTS = parse_requirements([
    {
        "interface": "batten.messaging.channels/1",
        "resource": "reviews",
        "mode": "queue",
        "subscriptions": ["work"],
        "profiles": ["review-json-v1"],
        "operations": [
            "publish",
            "lookup",
            "receive",
            "ack",
            "retry",
            "reject",
            "extend",
        ],
        "features": ["idempotent_publish", "delayed_retry", "extend_visibility"],
    },
    {
        "interface": "batten.messaging.channels/1",
        "resource": "events",
        "mode": "topic",
        "subscriptions": ["audit", "email"],
        "profiles": ["review-json-v1"],
        "operations": ["publish", "receive", "ack"],
        "features": ["fanout"],
    },
])
MakeStore = Callable[[Callable[[], datetime]], Awaitable[Store]]


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)]
)
async def make_store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[MakeStore]:
    """A factory for handles on one backing store; each call opens a new handle."""
    sources: list[ConnectionSource] = []

    async def sqlite(clock: Callable[[], datetime]) -> Store:
        return SqliteMessageStore(tmp_path / "messages.sqlite3", clock)

    async def postgres(clock: Callable[[], datetime]) -> Store:
        database = request.getfixturevalue("store_database")
        source = ConnectionSource(SourceSettings(database, SCHEMA, max_size=2))
        sources.append(source)
        await source.prepare(COMPONENTS)
        store = PostgresMessageStore(source, "test-app", clock=clock)
        await store.provision(REQUIREMENTS)
        return store

    yield sqlite if request.param == "sqlite" else postgres
    for source in sources:
        await source.aclose()
