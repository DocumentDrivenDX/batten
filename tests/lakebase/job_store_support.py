from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from batten.jobs.memory import MemoryStore
from batten.jobs.sqlite import SqliteStore
from batten.postgres import ConnectionSource, SourceSettings, migrate
from batten.postgres.jobs import COMPONENT, PostgresJobs
from batten.umf_postgres.hosted import HostedConnection
from lakebase_fake import APP, LakebaseFake

STORES = [
    "memory",
    "sqlite",
    pytest.param("postgres", marks=pytest.mark.integration),
]
SCHEMA = "batten_store"
Make = Callable[..., PostgresJobs]


@pytest.fixture(scope="session")
def jobs_database(lakebase_fake: LakebaseFake) -> Iterator[str]:
    with lakebase_fake.database() as name:
        admin = HostedConnection(lakebase_fake.provisioning_dsn(name))
        with ThreadPoolExecutor(1) as pool:
            pool.submit(
                asyncio.run,
                migrate(
                    admin.conninfo,
                    SCHEMA,
                    [APP],
                    [COMPONENT],
                    password=admin.async_password,
                ),
            ).result()
        yield name


@asynccontextmanager
async def jobs_factory(
    lakebase_fake: LakebaseFake, jobs_database: str
) -> AsyncGenerator[Make]:
    sources: list[ConnectionSource] = []
    application = "app-" + secrets.token_hex(4)
    login = HostedConnection(
        lakebase_fake.conninfo(jobs_database, APP),
        lakebase_fake.credentials().password_sync,
    )

    def build(**options: Any) -> PostgresJobs:
        options.setdefault("lease", timedelta(0))
        source = ConnectionSource(
            SourceSettings(login.conninfo, SCHEMA, max_size=4),
            password=login.async_password,
        )
        sources.append(source)
        return PostgresJobs(source, options.pop("application", application), **options)

    yield build
    for source in sources:
        await source.aclose()


@pytest.fixture
async def make_jobs(
    lakebase_fake: LakebaseFake, jobs_database: str
) -> AsyncIterator[Make]:
    async with jobs_factory(lakebase_fake, jobs_database) as make:
        yield make


@asynccontextmanager
async def stores(
    request: pytest.FixtureRequest, directory: Path
) -> AsyncGenerator[Callable[[], Any]]:
    if request.param == "memory":
        yield MemoryStore
    elif request.param == "sqlite":
        counter = iter(range(1000))
        yield lambda: SqliteStore(directory / f"jobs{next(counter)}.db")
    else:
        fake = request.getfixturevalue("lakebase_fake")
        database = request.getfixturevalue("jobs_database")
        async with jobs_factory(fake, database) as make:
            yield make
