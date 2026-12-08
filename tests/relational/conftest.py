"""Two backends for the same `TablePort` cases: `LocalTables` on a pgserver cluster and
`HostedTables` on the TLS fake of Lakebase."""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from approval_desk.cli import application
from approval_desk.operations import ApprovalOperations
from relational_backends import Backend
from batten.asgi import LocalIdentities
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.hosted_tables import HostedTables
from batten.umf_postgres.local import LocalTables, initialize
from batten.umf_postgres.local.tables import install_tables
from lakebase_fake import APP, LakebaseFake, cluster

ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "examples/approval-desk/model/approval.umf.json"


@pytest.fixture(scope="session")
def lakebase_fake() -> Iterator[LakebaseFake]:
    with cluster() as fake:
        yield fake


def _parts(tmp_path: Path) -> tuple[Any, LocalIdentities, dict[str, str]]:
    assets = tmp_path / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "index.html").write_text("<h1>app</h1>")
    app = application(MODEL, assets)
    identities = LocalIdentities(app.people, max_sessions=32, ttl_seconds=600.0)
    return app, identities, {r: s for s, r in app.native_people.items()}


@asynccontextmanager
async def _local(tmp_path: Path) -> AsyncGenerator[Backend, None]:
    app, identities, subjects = _parts(tmp_path)
    data = tmp_path / "data"
    await initialize(data, MODEL, app.database, app.native_people, app.memberships)

    async def build() -> Backend:
        tables = LocalTables(data, MODEL, identities)
        await tables.open()
        backend = Backend(
            "local",
            ApprovalOperations(tables.provider, subjects),
            identities,
            tables,
            reopen,
            lambda: tables.server.cleanup(),
            tables.aclose,
        )
        return backend

    async def reopen() -> Backend:
        return await build()

    first = await build()
    try:
        yield first
    finally:
        await first.close()


@asynccontextmanager
async def _hosted(tmp_path: Path, fake: LakebaseFake) -> AsyncGenerator[Backend, None]:
    app, identities, subjects = _parts(tmp_path)
    material = os.urandom(64)
    with fake.database() as database:
        import psycopg

        with psycopg.connect(fake.provisioning_dsn(database), autocommit=True) as admin:
            install_tables(
                admin, MODEL, app.database, app.native_people, app.memberships, APP
            )
        credentials = fake.credentials()
        hosted = HostedConnection(
            fake.conninfo(database, APP),
            credentials.password_sync,
            credentials.invalidate,
        )

        async def build() -> Backend:
            tables = HostedTables(hosted, MODEL, identities, material)
            await tables.open()
            return Backend(
                "hosted-fake",
                ApprovalOperations(tables.provider, subjects),
                identities,
                tables,
                reopen,
                lambda: fake.suspend(refuse=1000),
                tables.aclose,
            )

        async def reopen() -> Backend:
            return await build()

        first = await build()
        try:
            yield first
        finally:
            fake.proxy.refuse = 0
            await first.close()


@pytest.fixture(params=["local", "hosted-fake"])
async def backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncGenerator[Backend, None]:
    if request.param == "local":
        source = _local(tmp_path)
    else:
        source = _hosted(tmp_path, request.getfixturevalue("lakebase_fake"))
    async with source as running:
        yield running
