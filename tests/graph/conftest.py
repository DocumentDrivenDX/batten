"""Every graph test runs on the SQLite store and, as an integration test, on PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import graphstores
import pytest
from batten.graph.sqlite import SqliteGraphStore
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.graph import PostgresGraphStore
from pgsupport import SCHEMA


@pytest.fixture(
    params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)],
    autouse=True,
)
async def graph_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[str]:
    sources: list[ConnectionSource] = []
    if request.param == "sqlite":
        graphstores.new_store = lambda: SqliteGraphStore(tmp_path / "graph.sqlite3")
    else:
        database = request.getfixturevalue("store_database")

        def postgres() -> PostgresGraphStore:
            source = ConnectionSource(SourceSettings(database, SCHEMA, max_size=2))
            sources.append(source)
            return PostgresGraphStore(source, "test-app", "work")

        graphstores.new_store = postgres
    yield request.param
    graphstores.new_store = None
    for source in sources:
        await source.aclose()
