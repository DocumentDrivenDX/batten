from __future__ import annotations

import asyncio
import base64
import os
from collections.abc import AsyncGenerator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import httpx2 as httpx
import psycopg
import pytest
from batten.contracts import OperationCall, OperationOutcome
from batten.hosting.databricks import _deployment
from batten.hosting.databricks.__main__ import create_app
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._relational import HOSTED, DataBinding
from batten.hosting.databricks._server import serve
from batten.hosting.databricks._stores import COMPONENTS, provision_stores
from batten.hosting.databricks.embedded import EmbeddedHost
from batten.hosting.databricks.identity import TokenVerifier
from batten.lakebase import LakebasePin
from batten.testing import FakeWorkspace, embedded_host
from batten.umf_postgres.hosted import HostedConnection
from batten.umf_postgres.local.tables import install_tables
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, ENDPOINT, LakebaseFake, free_port
from lifespan_driver import lifespan_of
from pgsupport import q
from refusals import said_nothing_native
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp
from table_deployment import (
    ANA,
    AUTHORIZATION,
    BEN,
    CAM,
    CONFIGURATION,
    MEMBERSHIPS,
    MODEL,
    ORIGIN,
    PEOPLE,
    headers,
    roles,
    table_deployment,
)

pytestmark = pytest.mark.integration

LIMIT = 2
KEY = b"k" * 32
STORES = {
    "schema": "batten_store",
    "components": [name for name in COMPONENTS if name != "vector"],
    "sharesApplicationData": True,
    "agent": {"schema": "batten_agent"},
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


def install(fake: LakebaseFake, database: str, model: Path = MODEL) -> None:
    with psycopg.connect(fake.provisioning_dsn(database), autocommit=True) as db:
        install_tables(db, model, CONFIGURATION, PEOPLE, MEMBERSHIPS, APP)


class Place:
    def __init__(
        self,
        fake: LakebaseFake,
        database: str,
        path: Path,
        mode: str,
        bindings: DatabricksBindings | None = None,
        verifier: TokenVerifier | None = None,
        workspace: FakeWorkspace | None = None,
        **declared: Any,
    ):
        self.bindings, self.verifier, self.workspace = bindings, verifier, workspace
        self.fake, self.database, self.path = fake, database, path
        pin = LakebasePin(fake.host, database, ENDPOINT)
        given: dict[str, Any] = {"stores": {"stores": STORES, "messaging": []}}
        given.update(declared)
        self.deployment, archive, approval = table_deployment(
            path / "deployment",
            DataBinding(HOSTED, pin),
            mode=mode,
            **given,
        )
        self.release = (archive, path / "deployment", approval)

    async def provision(self) -> None:
        admin = HostedConnection(self.fake.provisioning_dsn(self.database))
        await provision_stores(self.deployment, admin, [APP])

    def connection(self) -> HostedConnection:
        credentials = self.fake.credentials()
        return HostedConnection(
            self.fake.conninfo(self.database, APP),
            credentials.password_sync,
            credentials.invalidate,
            max_concurrent=LIMIT,
        )

    def app(self) -> ASGIApp:
        settings: dict[str, Any] = {
            "audit": self.path / "audit",
            "verifier": self.verifier,
            "ledger_key": KEY,
            "host_material": os.urandom(64),
            "bindings": self.bindings,
        }
        if self.deployment.mode == "standalone":
            return create_app(
                self.deployment, self.connection(), origin=ORIGIN, **settings
            )
        return embedding(
            embedded_over(
                self.release,
                self.connection(),
                self.path / "audit",
                self.bindings,
                workspace=self.workspace,
            )
        )

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(
            self.fake.admin + f" dbname={self.database}", autocommit=True
        ) as db:
            return db.execute(q(statement)).fetchall()


def embedded_over(
    release: tuple[Path, Path, str],
    database: HostedConnection,
    audit: Path,
    bindings: DatabricksBindings | None = None,
    identity_key: str | None = None,
    workspace: FakeWorkspace | None = None,
) -> EmbeddedHost:
    keys = {
        "BATTEN_LEDGER_KEY": base64.urlsafe_b64encode(KEY).decode(),
        "BATTEN_HOST_MATERIAL": base64.urlsafe_b64encode(os.urandom(64)).decode(),
        **({} if identity_key is None else {"BATTEN_IDENTITY_KEY": identity_key}),
    }
    with patch.dict(os.environ, keys), ExitStack() as stack:
        signed_in = workspace is not None
        found = workspace or stack.enter_context(FakeWorkspace())
        return embedded_host(
            *release,
            workspace=found,
            database=database,
            origin=ORIGIN,
            audit=audit,
            bindings=bindings,
            identity="token" if signed_in else "headers",
        )


def embedded_app(*given: Any, **more: Any) -> ASGIApp:
    return embedding(embedded_over(*given, **more))


def embedding(host: EmbeddedHost) -> ASGIApp:
    async def mine(request: Request) -> Response:
        found = await host.invoke(request, "list_requests", {})
        rows = cast("list[dict[str, str]]", found.result["rows"])
        return JSONResponse([row["title"] for row in rows])

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with host.open():
            yield

    app = Starlette(
        lifespan=lifespan,
        routes=[Route("/mine", mine), Mount("/api", app=host.api)],
    )
    app.add_middleware(host.gate)
    return host.front(app)


@asynccontextmanager
async def running(app: ASGIApp) -> AsyncGenerator[httpx.AsyncClient]:
    async with (
        lifespan_of(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN
        ) as client,
    ):
        yield client


async def post(
    client: httpx.AsyncClient,
    person: str,
    operation: str,
    key: str | None = None,
    **inputs: str,
) -> httpx.Response:
    return await client.post(
        f"/api/operations/{operation}",
        headers=headers(person),
        json={
            "inputs": {name: {"string": value} for name, value in inputs.items()},
            "key": None if key is None else uuid5(NAMESPACE_URL, key).hex,
        },
    )


def submit(client: httpx.AsyncClient, person: str, name: str) -> Any:
    return post(
        client,
        person,
        "submit_request",
        f"key-{name}",
        id=name,
        title=name,
        revision="1",
    )


async def listed(client: httpx.AsyncClient, person: str) -> list[str]:
    answer = await post(client, person, "list_requests")
    assert answer.status_code == 200, answer.text
    return [row["id"] for row in answer.json()["result"]["rows"]]


@pytest.fixture(params=["standalone", "embedded"])
async def place(
    request: pytest.FixtureRequest, lakebase_fake: LakebaseFake, tmp_path: Path
) -> AsyncGenerator[Place, None]:
    with lakebase_fake.database() as database:
        found = Place(lakebase_fake, database, tmp_path, request.param)
        await found.provision()
        install(lakebase_fake, database)
        yield found


async def test_people_call_their_tables_through_the_host(place: Place) -> None:
    async with running(place.app()) as client:
        first = await submit(client, ANA, "laptop")
        assert (first.status_code, first.json()["result"]) == (
            200,
            {"status": "applied"},
        )
        again = await submit(client, ANA, "laptop")
        assert again.json()["result"] == {"status": "recovered"}
        assert (await submit(client, CAM, "chair")).status_code == 200
        assert await listed(client, ANA) == ["laptop"]
        assert await listed(client, BEN) == ["chair", "laptop"]
        if place.deployment.mode == "embedded":
            own = await client.get("/mine", headers=headers(CAM))
            assert own.json() == ["chair"]

        decision = {
            "id": "laptop",
            "state": "approved",
            "revision": "2",
            "expected_revision": "1",
        }
        refused = await post(client, ANA, "decide_request", "d1", **decision)
        assert (refused.status_code, refused.json()["status"]) == (403, "denied")
        done = await post(client, BEN, "decide_request", "d2", **decision)
        assert done.status_code == 200, done.text
        stale = await post(client, BEN, "decide_request", "d3", **decision)
        assert (stale.status_code, stale.json()["code"]) == (409, "no_row")
        edit = await post(client, BEN, "edit_request", "e1", id="laptop", title="x")
        assert (edit.status_code, edit.json()["status"]) == (403, "denied")
    record = place.sql(
        "SELECT operation, status FROM batten_store.audit_events"
        " WHERE operation = 'submit_request' ORDER BY seq"
    )
    assert (
        record == [("submit_request", "started"), ("submit_request", "succeeded")] * 3
    )


async def test_table_calls_stay_inside_the_connection_budget(place: Place) -> None:
    most, done = 0, asyncio.Event()

    async def watch() -> None:
        nonlocal most
        async with await psycopg.AsyncConnection.connect(
            place.fake.admin, autocommit=True
        ) as db:
            while not done.is_set():
                row = await (
                    await db.execute(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = %s"
                        " AND application_name LIKE 'batten.approval.%%'",
                        (place.database,),
                    )
                ).fetchone()
                assert row is not None
                most = max(most, int(row[0]))

    async with running(place.app()) as client:
        watcher = asyncio.create_task(watch())
        try:
            for start in range(0, 12, 4):
                answers = await asyncio.gather(
                    *(submit(client, ANA, f"r{n:02}") for n in range(start, start + 4))
                )
                assert [a.status_code for a in answers] == [200] * 4
        finally:
            done.set()
        await watcher
        assert len(await listed(client, ANA)) == 12
    assert 1 <= most <= LIMIT + 1


async def refusal(app: ASGIApp) -> str:
    with pytest.raises(ValueError) as refused:
        async with running(app):
            pytest.fail("the host started")
    return str(refused.value)


async def test_the_host_never_installs_or_accepts_another_model(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    with lakebase_fake.database() as database:
        place = Place(lakebase_fake, database, tmp_path, "standalone")
        await place.provision()
        assert "tables are not installed" in await refusal(place.app())
        install(lakebase_fake, database)
        place.deployment = replace(
            place.deployment, source=place.deployment.source + b"\n"
        )
        assert "installed model differs" in await refusal(place.app())


@pytest.mark.parametrize("mode", ["standalone", "embedded"])
@pytest.mark.parametrize(
    ("broken", "said"),
    [
        (None, "tables are not installed; run tables-migrate --install"),
        (
            "ALTER TABLE batten_tables.installation RENAME COLUMN metadata TO fabricated",
            "tables_start_refused (SQLSTATE 42703)",
        ),
        (
            "REVOKE USAGE ON SCHEMA batten_tables FROM PUBLIC, batten_app_login",
            "tables_start_refused (SQLSTATE 42501)",
        ),
    ],
)
def test_a_failed_start_logs_a_code_and_not_the_servers_text(
    mode: str,
    broken: str | None,
    said: str,
    lakebase_fake: LakebaseFake,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with lakebase_fake.database() as database:
        place = Place(lakebase_fake, database, tmp_path, mode)
        asyncio.run(place.provision())
        if broken is not None:
            install(lakebase_fake, database)
            place.sql(f"SELECT 1; {broken}")
        with pytest.raises(SystemExit) as left:
            serve(place.app(), free_port())
    assert left.value.code == 3
    printed = capsys.readouterr()
    shown = caplog.text + printed.err + printed.out
    assert said in shown
    for text in ("psycopg", "LINE 1", "does not exist", "permission denied"):
        assert text not in shown
    said_nothing_native(lakebase_fake, shown)


@pytest.mark.parametrize("mode", ["standalone", "embedded"])
async def test_a_denied_snapshot_never_reaches_its_hook(
    mode: str, lakebase_fake: LakebaseFake, tmp_path: Path
) -> None:
    called: list[str] = []

    async def hook(
        call: OperationCall, _context: object, _proceed: object
    ) -> OperationOutcome:
        called.append(call.actor.subject)
        return OperationOutcome("succeeded", "", {"answered_by": "hook"})

    model = tmp_path / "model.umf.json"
    model.write_bytes(MODEL.read_bytes().replace(b'"edit_request"', b'"snapshot"'))
    with lakebase_fake.database() as database:
        place = Place(
            lakebase_fake,
            database,
            tmp_path,
            mode,
            DatabricksBindings(hooks={"snapshot": hook}),
            source=model.read_bytes(),
            authorization={**AUTHORIZATION, "snapshot": roles("reviewer")},
            stores={"stores": STORES, "messaging": [], "hooks": ["snapshot"]},
        )
        await place.provision()
        install(lakebase_fake, database, model)
        async with running(place.app()) as client:
            refused = await post(client, ANA, "snapshot", "s1", id="x", title="x")
            assert (refused.status_code, refused.json()["code"]) == (403, "denied")
            assert called == []
            done = await post(client, BEN, "snapshot", "s2", id="x", title="x")
            assert done.json()["result"] == {"answered_by": "hook"}, done.text
        assert called == [BEN]
        assert place.sql(
            "SELECT operation, status FROM batten_store.audit_events"
            " WHERE operation = 'snapshot' ORDER BY seq"
        ) == [
            ("snapshot", "denied"),
            ("snapshot", "started"),
            ("snapshot", "succeeded"),
        ]


async def test_a_person_without_a_database_role_is_not_served(place: Place) -> None:
    place.sql(
        "UPDATE batten_tables.installation SET metadata ="
        f" metadata #- '{{people,{CAM}}}' RETURNING 1"
    )
    async with running(place.app()) as client:
        answer = await post(client, CAM, "list_requests")
        assert (answer.status_code, answer.json()["result"]) == (503, {}), answer.text


__all__ = ["lakebase_fake"]
