"""The deployed Databricks host with the `audit` component, on local PostgreSQL 18. The UMF worker
is replaced by a fake; nothing here ran on a workspace."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import httpx2 as httpx
import psycopg
import pytest
from batten.hosting.databricks import __main__ as main
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks._deployment import Deployment
from batten.permissions import PermissionsError
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.permissions import LedgerKeys, PostgresEventStore
from pgsupport import LOGIN, PgServer, q
from test_databricks_capabilities import Provider, approve, deploy
from test_databricks_realtime import ORIGIN, SETTINGS, SIGNED_IN

pytestmark = pytest.mark.integration
KEY = b"k" * 32
STORES = {
    "schema": "batten_store",
    "components": ["permissions", "realtime", "audit"],
    "sharesApplicationData": True,
    "realtime": {"audiences": {"invoices": "everyone", "inbox": "everyone"}},
}
CHANGE = {"inputs": {}, "key": "a" * 32}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


class Host:
    def __init__(
        self, deployment: Deployment, server: PgServer, database: str, root: Path
    ) -> None:
        self.deployment, self.server, self.database = deployment, server, database
        self.root, self.provider = root, Provider()

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[httpx.AsyncClient]:
        app = main.create_app(
            self.deployment,
            self.server.conninfo(LOGIN, self.database),
            ORIGIN,
            self.root / "audit",
            ledger_key=KEY,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=ORIGIN,
                headers={**SIGNED_IN, "origin": ORIGIN},
            ) as client,
        ):
            yield client

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(
            self.server.conninfo("postgres", self.database), autocommit=True
        ) as db:
            found = db.execute(q(statement))
            return found.fetchall() if found.description else []

    def rows(self) -> list[tuple[Any, ...]]:
        return self.sql(
            "SELECT operation, status, mutation FROM batten_store.audit_events"
            " ORDER BY seq"
        )


@pytest.fixture
async def host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Any,
) -> Host:
    """On a migrated database, with its permission requests approved."""
    deployment = deploy(tmp_path, {**SETTINGS, "stores": STORES})
    database = new_database(True)
    found = Host(deployment, pg_server, database, tmp_path)

    @contextmanager
    def stage(*_: object) -> Generator[tuple[Provider, Path]]:
        yield found.provider, Path(mkdtemp(dir=tmp_path))

    monkeypatch.setattr(_serving, "stage", stage)
    with pytest.raises(PermissionsError, match="permission_pending"):
        async with found.running():
            pass
    source = ConnectionSource(
        SourceSettings(pg_server.conninfo(LOGIN, database), "batten_store")
    )
    try:
        store = PostgresEventStore(source, keys=LedgerKeys(KEY))
        await approve(store, deployment)  # ty: ignore[invalid-argument-type]
    finally:
        await source.aclose()
    return found


async def test_the_record_outlives_the_host_and_its_disk(host: Host) -> None:
    async with host.running() as client:
        reply = await client.post("/api/operations/submit", json=CHANGE)
        assert reply.status_code == 200, reply.text
    expected = [("submit", "started", True), ("submit", "succeeded", True)]
    assert host.rows() == expected
    (host.root / "audit/audit.jsonl").unlink()  # an App's disk does not survive
    async with host.running() as client:
        await client.post("/api/operations/submit", json={**CHANGE, "key": "b" * 32})
    assert host.rows() == expected * 2


async def test_a_call_the_table_does_not_take_never_reaches_the_worker(
    host: Host,
) -> None:
    async with host.running() as client:
        host.sql("ALTER TABLE batten_store.audit_events RENAME TO elsewhere")
        reply = await client.post("/api/operations/submit", json=CHANGE)
        assert reply.json()["code"] == "capture_unavailable"
        assert reply.json()["status"] == "unavailable"
        assert host.provider.calls == []
        host.sql("ALTER TABLE batten_store.elsewhere RENAME TO audit_events")


async def test_a_change_whose_ending_is_not_recorded_is_uncertain(host: Host) -> None:
    host.sql(
        "ALTER TABLE batten_store.audit_events ADD CONSTRAINT no_end"
        " CHECK (status <> 'succeeded')"
    )
    async with host.running() as client:
        reply = await client.post("/api/operations/submit", json=CHANGE)
    assert reply.json()["status"] == "uncertain"
    assert len(host.provider.calls) == 1
    assert host.rows() == [("submit", "started", True)]


async def test_refusals_at_the_gate_are_kept_but_cannot_flood_the_table(
    host: Host,
) -> None:
    async with host.running() as client:
        for _ in range(25):
            refused = await client.get(
                "/api/session", headers={"x-forwarded-email": "stranger@example.org"}
            )
            assert refused.status_code == 403
    assert host.rows() == [("identity:refused", "unknown", False)] * 10


async def test_the_host_refuses_to_start_without_the_table(
    host: Host,
) -> None:
    host.sql("DELETE FROM batten_store.store_migrations WHERE component = 'audit'")
    with pytest.raises(ValueError, match="store migration required: audit"):
        async with host.running():
            pass
