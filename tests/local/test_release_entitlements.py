"""A prepared release's entitlements on the three hosts that serve one, against real
PostgreSQL 18 (CONTRACT-035). Nothing here ran on a workspace."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from batten.hosting.databricks import __main__ as standalone
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._capabilities import DatabricksBindings
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._platforms import APPS_PLATFORM
from batten.hosting.databricks._preparation import prepare
from batten.hosting.databricks._stage import stage
from batten.hosting.databricks.identity import DatabricksIdentities, Verified
from batten.hosting.local._app_cli import run_bundled_app
from batten.hosting.local._bundle import _archive_contents
from batten.hosting.local.artifacts import prepare_release
from batten.testing import FakeWorkspace, Me, embedded_host
from batten.umf_postgres import hosted
from batten.umf_postgres.local import hosted_engine
from batten.umf_postgres.local.install_plan import write_install_plan
from batten.umf_postgres.local.prepared import PreparedCommand
from pgsupport import LOGIN, PgServer
from prepare_postgres_install import compile_install_statements
from release_fixture import (
    CAPABILITIES,
    ENTITLEMENTS,
    EXPECTED,
    LOCAL_USER,
    StoreEngine,
    release,
)
from starlette.testclient import TestClient
from starlette.types import ASGIApp
from test_databricks_embedded import example
from test_databricks_jobs_deployment import identities
from test_databricks_realtime import ORIGIN, SIGNED_IN

TOKEN = "fabricated-token"
STORES = {
    "stores": {
        "schema": "batten_store",
        "components": ["audit"],
        "sharesApplicationData": True,
    }
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)


def inputs(item: str | None) -> dict[str, object]:
    return {"title": "new", **({} if item is None else {"id": item})}


RELEASED: dict[str, tuple[Path, Path, str]] = {}


def deployed(directory: Path, mode: str) -> Deployment:
    folder = directory / mode
    folder.mkdir()
    archive, _ = release(folder)
    for name in ("app.js", "app.css"):
        (folder / name).write_text("")
    people, stores = folder / "people.json", folder / "stores.json"
    people.write_text(json.dumps(identities(service=False)))
    stores.write_text(json.dumps(STORES))
    approval = prepare(
        archive,
        folder,
        people,
        "postgres:example/app",
        None,
        stores if mode == "embedded" else None,
        mode=mode,
        source=folder,
        authors=("user:author@example.invalid",),
    )
    RELEASED[mode] = (archive, folder, approval)
    return load(folder, archive, approval)


class Workspace:
    def __init__(self, groups: frozenset[str] | None = frozenset({"g-1"})) -> None:
        self.groups = groups

    async def __call__(self, token: str) -> Verified | None:
        if token != TOKEN:
            return None
        person = ("123", "person@example.org")
        return person if self.groups is None else (*person, self.groups)


@contextmanager
def served(
    deployment: Deployment,
    database: str,
    audit: Path,
    groups: frozenset[str] | None = frozenset({"g-1"}),
) -> Generator[ASGIApp]:
    if deployment.mode == "standalone":
        yield standalone.create_app(
            deployment,
            database,
            ORIGIN,
            audit,
            DatabricksBindings(engine=StoreEngine),
            verifier=Workspace(groups),
        )
        return
    archive, folder, approval = RELEASED[deployment.mode]
    person = Me("123", "person@example.org", {g: g for g in groups or ()})
    with FakeWorkspace(people={TOKEN: person}) as workspace:
        host = embedded_host(
            archive,
            folder,
            approval,
            workspace=workspace,
            database=database,
            origin=ORIGIN,
            audit=audit,
            bindings=DatabricksBindings(engine=StoreEngine),
        )
        yield host.front(example().create_app(host))


def renamed(http: TestClient, item: str | None, key: int) -> tuple[str, str | None]:
    at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"inputs": inputs(item), "key": f"{key:032x}", "issued_at": at}
    answer = http.post("/api/operations/rename", json=body).json()
    return answer["status"], answer["code"]


@pytest.mark.integration
def test_the_databricks_hosts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg_server: PgServer,
    new_database: Callable[[bool], str],
) -> None:
    for module in (hosted, hosted_engine):
        monkeypatch.setattr(module, "require_tls_dsn", lambda dsn: dsn)
    name = new_database(True)
    database = pg_server.conninfo(LOGIN, name)
    alone, inside = deployed(tmp_path, "standalone"), deployed(tmp_path, "embedded")
    with stage(alone, database, engine=StoreEngine) as (worker, _):
        worker.provision(pg_server.conninfo("postgres", name), LOGIN, seed=True)
    key = 0
    headers = {**SIGNED_IN, "origin": ORIGIN, "x-forwarded-access-token": TOKEN}
    for deployment in (alone, inside):
        audit = tmp_path / f"audit-{deployment.mode}"
        with (
            served(deployment, database, audit) as app,
            TestClient(app, base_url=ORIGIN, headers=headers) as http,
        ):
            for item, expected in EXPECTED.items():
                key += 1
                assert renamed(http, item, key) == expected, (deployment.mode, item)
            read = http.post("/api/operations/locate", json={"inputs": {"id": "a1"}})
            assert read.json()["result"]["parent_id"] == "A"
        refused: list[tuple[frozenset[str] | None, str]] = [
            (frozenset(), "not_entitled")
        ]
        if deployment.mode == "standalone":
            refused.append((None, "entitlement_unavailable"))
        for groups, code in refused:
            with (
                served(deployment, database, audit, groups) as app,
                TestClient(app, base_url=ORIGIN, headers=headers) as http,
            ):
                key += 1
                assert renamed(http, "a1", key)[1] == code, deployment.mode
    with (
        stage(alone, database, engine=StoreEngine) as (worker, _),
        worker.session() as db,
    ):
        db.execute("SET ROLE batten_guard_runner")
        titles = dict(db.execute("SELECT id, title FROM app_data.items").fetchall())
    assert {i for i, title in titles.items() if title != "old"} == {"a1"}


@pytest.mark.integration
async def test_the_local_prepared_runner(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = {"directory": {"read": ["self", "people"]}}
    archive, digest = release(tmp_path, {**CAPABILITIES, **directory})
    with archive.open("rb") as raw:
        files = _archive_contents(raw)
    command = PreparedCommand(digest, json.loads(files["prepared.json"]))
    plan = write_install_plan(command, compile_install_statements(command))
    (tmp_path / "plan.json").write_bytes(plan)

    async def run(actor: str, item: str | None, key: int) -> tuple[str, str | None]:
        capsys.readouterr()
        args = argparse.Namespace(
            data=tmp_path / "data",
            port=8999,
            init=key == 1,
            readmit=False,
            prepared=None,
            prepared_sha256=digest,
            postgres_install=tmp_path / "plan.json",
            postgres_install_sha256=_deployment.digest(plan),
            max_request_bytes=None,
            operation="rename",
            actor=actor,
            inputs=json.dumps(inputs(item)),
            key=f"{key:032x}",
            phase="invoke",
            issued_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            cursor=None,
            profile=None,
        )
        await run_bundled_app(args, files, StoreEngine)
        answer = json.loads(capsys.readouterr().out)
        return answer["status"], answer["code"]

    for key, (item, expected) in enumerate(EXPECTED.items(), 1):
        assert await run(LOCAL_USER, item, key) == expected, item
    assert await run("g-1", "a1", 99) == ("denied", "not_entitled")


def test_entitlements_need_verified_tokens(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="need token verification"):
        standalone.create_app(
            deployed(tmp_path, "standalone"), "host=unused", ORIGIN, tmp_path / "audit"
        )


@pytest.mark.parametrize(
    ("capabilities", "refusal"),
    [
        ({"resources": CAPABILITIES["resources"]}, "invalid resources"),
        ({**CAPABILITIES, "resources": {"rename": {"kind": "item"}}}, "invalid res"),
        ({**CAPABILITIES, "resources": []}, "invalid resources"),
        (
            {"entitlements": {**ENTITLEMENTS, "actions": []}},
            "invalid_declaration",
        ),
    ],
)
def test_a_release_with_an_invalid_declaration_is_refused(
    tmp_path: Path, capabilities: object, refusal: str
) -> None:
    archive, _ = release(tmp_path, capabilities)
    with pytest.raises(ValueError, match=refusal):
        prepare_release(archive.read_bytes())


async def test_groups_outlive_the_check_by_one_window(tmp_path: Path) -> None:
    now = [0.0]
    workspace = Workspace()
    found = DatabricksIdentities(
        deployed(tmp_path, "standalone"),
        workspace,
        verification_ttl=60.0,
        clock=lambda: now[0],
        platform=APPS_PLATFORM,
    )
    person = await found.resolve(_request())
    assert person is not None and found.groups(person) is None
    assert await found.refusal(person, TOKEN) is None
    now[0] = 119.0
    assert found.groups(person) == {"g-1"}
    now[0] = 120.0
    assert found.groups(person) is None


def _request() -> Any:
    from starlette.requests import Request

    headers = [(k.encode(), v.encode()) for k, v in SIGNED_IN.items()]
    return Request({"type": "http", "headers": headers})
