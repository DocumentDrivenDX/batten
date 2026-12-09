"""The store tests' database fixtures on a Lakebase database, for the workspace job.

Loaded with `-p workspace_fixtures` in place of `tests/conftest.py`. One identity owns and runs
everything (a Lakebase project has no superuser to hand out), so tests that need a separate
provisioner and runtime login are not part of the run. Each test gets its own database cloned from
a migrated template, as the native fixtures do."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import psycopg
import pytest
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily, migrate
from batten.postgres.permissions import LedgerKeys
from pgsupport import SCHEMA, TEMPLATE, TEMPLATE_COMPONENTS
from psycopg import sql
from psycopg.conninfo import make_conninfo
from workspace_support import conninfo, credential, load, setting, token


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--workspace-config", default=None)


@pytest.fixture(scope="session", autouse=True)
def workspace_config(request: pytest.FixtureRequest) -> None:
    path = request.config.getoption("--workspace-config")
    if path:
        load(path)


@dataclass(frozen=True)
class LakebaseServer:
    """What `PgServer` is to the native tests: connection strings with a fresh credential."""

    def conninfo(self, user: str, database: str) -> str:
        return make_conninfo(conninfo(), dbname=database, password=credential())

    def execute(
        self, statement: sql.SQL | sql.Composed, database: str | None = None
    ) -> None:
        with psycopg.connect(
            self.conninfo("", database or setting("DATABASE")), autocommit=True
        ) as conn:
            conn.execute(statement)


@pytest.fixture(scope="session")
def pg_server() -> Iterator[LakebaseServer]:
    server = LakebaseServer()
    server.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEMPLATE)))
    with psycopg.connect(server.conninfo("", TEMPLATE), autocommit=True) as template:
        template.execute("CREATE EXTENSION IF NOT EXISTS vector")
    with ThreadPoolExecutor(1) as pool:  # a loop may already be running in the caller
        pool.submit(
            asyncio.run,
            migrate(
                conninfo_for(TEMPLATE),
                SCHEMA,
                [setting("USER")],
                TEMPLATE_COMPONENTS,
                password=token,
            ),
        ).result()
    yield server


def conninfo_for(database: str) -> str:
    return make_conninfo(conninfo(), dbname=database)


@pytest.fixture
def new_database(pg_server: LakebaseServer) -> Iterator[Callable[[bool], str]]:
    made: list[str] = []

    def make(template: bool = True) -> str:
        name = f"t_{secrets.token_hex(6)}"
        extra = (
            sql.SQL(" TEMPLATE {}").format(sql.Identifier(TEMPLATE))
            if template
            else sql.SQL("")
        )
        pg_server.execute(
            sql.SQL("CREATE DATABASE {}{}").format(sql.Identifier(name), extra)
        )
        made.append(name)
        return name

    yield make
    for name in made:
        pg_server.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(name)
            )
        )


@pytest.fixture
def store_database(
    pg_server: LakebaseServer, new_database: Callable[[bool], str]
) -> str:
    """Runtime conninfo for a fresh database. The credential is minted now and lives about an
    hour, longer than any one test."""
    return pg_server.conninfo("", new_database(True))


@pytest.fixture
def ledger_keys() -> LedgerKeys:
    return LedgerKeys(secrets.token_bytes(32))


@pytest.fixture
async def store_source(store_database: str) -> AsyncIterator[ConnectionSource]:
    source = ConnectionSource(SourceSettings(store_database, SCHEMA, max_size=4))
    await source.prepare(TEMPLATE_COMPONENTS)
    yield source
    await source.aclose()


@pytest.fixture
async def store_family(store_source: ConnectionSource) -> StoreFamily:
    return StoreFamily(store_source, "test-app")
