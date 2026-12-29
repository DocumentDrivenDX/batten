"""One built release with a `companion:<id>` fixture identity, served by the local host and the
standalone Databricks host against real PostgreSQL 18 and its real Node worker (SD-023). The
worker writes who called it into a row, so each store holds the subject its host used: the
local host names the caller `actor`, and the Databricks host gives its identity."""

from __future__ import annotations

import json
from collections.abc import Callable, Generator
from pathlib import Path

import httpx2 as httpx
import pytest
import uvicorn
from _stream import free_port
from _ungated import cli_args
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import load
from batten.hosting.databricks._stage import stage
from batten.hosting.local import _app_cli
from batten.hosting.local._app_cli import run_bundled_app
from batten.hosting.local._bundle import _archive_contents
from batten.hosting.local._companions import CompanionListener
from batten.umf_postgres import hosted
from batten.umf_postgres.local import hosted_worker
from batten.umf_postgres.local.install_plan import write_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand
from batten.umf_postgres.local.provision import GUARD_ROLES
from pgsupport import LOGIN, PgServer
from prepare_databricks_app import prepare
from prepare_postgres_install import compile_install_statements
from psycopg import sql
from release_fixture import WORKER, release
from starlette.applications import Starlette
from starlette.testclient import TestClient
from test_companions import short_directory
from test_databricks_realtime import ORIGIN

USER = "user:person@example.org"
SUBJECT = "companion:helper"
DECLARED = {"companions": [{"id": "helper", "operations": ["rename"]}]}
SIGNS = WORKER.replace("call.inputs.title", "call.actor ?? call.identity.id")
pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


@pytest.fixture
def socket() -> Generator[Path]:
    with short_directory() as root:
        yield root / "helper.sock"


@pytest.fixture
def no_guard_roles(pg_server: PgServer) -> Generator[None]:
    """Provisioning creates the guard roles, which belong to the whole test cluster and outlive
    the database. Ask for this before `new_database`, whose databases must be dropped first."""

    def drop() -> None:
        for role in GUARD_ROLES:
            pg_server.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
            )

    drop()
    yield
    drop()


@pytest.fixture
def built(tmp_path: Path) -> tuple[Path, str, bytes]:
    helper: dict[str, object] = {"id": SUBJECT, "name": "Helper", "roles": ["member"]}
    return release(tmp_path, DECLARED, actors=[helper], worker=SIGNS)


async def _renamed(listener: CompanionListener) -> None:
    """The companion renames item `a1` with this start's token."""
    listener.open().close()
    token = listener.companion.token_file.read_text()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=listener), base_url="http://companion"
    ) as client:
        reply = await client.post(
            "/api/operations/rename",
            json={"inputs": {"id": "a1", "title": ""}, "key": "0" * 32},
            headers={"authorization": f"Bearer {token}"},
        )
    listener.close()
    assert (reply.status_code, reply.json()["status"]) == (200, "succeeded")


async def test_the_local_host(
    tmp_path: Path,
    built: tuple[Path, str, bytes],
    socket: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    archive, digest, _ = built
    with archive.open("rb") as raw:
        files = _archive_contents(raw)
    command = PreparedCommand(digest, json.loads(files["prepared.json"]))
    plan = write_install_plan(command, compile_install_statements(command))
    (tmp_path / "plan.json").write_bytes(plan)
    common = {
        "data": tmp_path / "data",
        "readmit": False,
        "prepared": None,
        "prepared_sha256": digest,
        "postgres_install": tmp_path / "plan.json",
        "postgres_install_sha256": _deployment.digest(plan),
        "max_request_bytes": None,
        "inputs": "{}",
        "key": None,
        "phase": "invoke",
        "issued_at": None,
        "cursor": None,
        "profile": None,
    }

    async def run(server: uvicorn.Server, listeners: list[CompanionListener]) -> None:
        app = server.config.app
        assert isinstance(app, Starlette)
        async with app.router.lifespan_context(app):
            await _renamed(*listeners)

    monkeypatch.setattr(_app_cli, "serve_alongside", run)
    serving = {"operation": None, "actor": None, "companion": [f"helper={socket}"]}
    await run_bundled_app(
        cli_args(**common, **serving, port=free_port(), init=True), files
    )
    capsys.readouterr()
    reading = {"operation": "snapshot", "actor": SUBJECT}
    await run_bundled_app(cli_args(**common, **reading, port=8999, init=False), files)
    items = json.loads(capsys.readouterr().out)["result"]["items"]
    assert {i["id"]: i["title"] for i in items if i["title"] != "old"} == {
        "a1": SUBJECT
    }


async def test_the_databricks_host(
    tmp_path: Path,
    built: tuple[Path, str, bytes],
    socket: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    no_guard_roles: None,
    new_database: Callable[[bool], str],
) -> None:
    for module in (hosted, hosted_worker):
        monkeypatch.setattr(module, "require_tls_dsn", lambda dsn: dsn)
    archive, _, worker = built
    for name in ("app.js", "app.css"):
        (tmp_path / name).write_text("")
    (tmp_path / "worker.mjs").write_bytes(worker)
    people = tmp_path / "people.json"
    people.write_text(
        json.dumps({
            "identityBindings": [{"principal": USER, "subject": "1@2", "key": "k"}],
            "roles": [{"role": "member", "principals": [USER, SUBJECT]}],
            "companions": [{"id": "helper", "socket": str(socket)}],
        })
    )
    approval = prepare(archive, tmp_path, people, "postgres:example/app")
    deployment = load(tmp_path, archive, approval)
    name = new_database(True)
    database = pg_server.conninfo(LOGIN, name)
    with stage(deployment, database) as (store, _):
        store.provision(pg_server.conninfo("postgres", name), LOGIN, seed=True)
    app = standalone.create_app(deployment, database, ORIGIN, tmp_path / "audit")
    with TestClient(app, base_url=ORIGIN):
        await _renamed(*app.state.companions)
    with stage(deployment, database) as (store, _), store.session() as db:
        db.execute("SET ROLE batten_guard_runner")
        titles = dict(db.execute("SELECT id, title FROM app_data.items").fetchall())
    assert {i: t for i, t in titles.items() if t != "old"} == {"a1": SUBJECT}
