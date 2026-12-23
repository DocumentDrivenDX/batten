"""The studio's records as UMF tables with Python operations on the embedded Databricks
host: no worker, each table command as the person, the operator's hooks around two of them."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx2 as httpx
import psycopg
import pytest
from batten.hosting.databricks import _deployment
from batten.hosting.databricks.embedded import DatabricksBindings
from batten.umf_postgres.local.tables import grant_batch, install_tables
from hosted_fixtures import lakebase_fake
from job_process import approve
from lakebase_fake import APP, LakebaseFake
from studio_records.hooks import HOOKS
from studio_records.model import BATCH_TABLES, CONFIGURATION, model
from studio_records.operations import DECLARED, StudioRecords
from table_deployment import ANA, BEN, CAM, SUBJECTS, headers
from test_served_tables import STORES, Place, running

pytestmark = pytest.mark.integration

__all__ = ["lakebase_fake"]

PEOPLE = {ANA: "studio_ana", BEN: "studio_ben", CAM: "studio_cam"}
MEMBERSHIPS = {"studio-builders": [ANA, BEN]}
MAY_CALL = {
    operation.id: ["builder", "member"] if not operation.mutation else ["builder"]
    for operation in DECLARED
}
ROSTER = {
    "identityBindings": [
        {"principal": person, "subject": subject, "key": f"key-{subject}"}
        for person, subject in SUBJECTS.items()
    ],
    "roles": [
        {"role": "builder", "principals": [ANA, BEN]},
        {"role": "member", "principals": [CAM]},
    ],
}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


@pytest.fixture
async def place(
    lakebase_fake: LakebaseFake, tmp_path: Path
) -> AsyncGenerator[Place, None]:
    source = json.dumps(model()).encode()
    (tmp_path / "studio.umf.json").write_bytes(source)
    with lakebase_fake.database() as database:
        found = Place(
            lakebase_fake,
            database,
            tmp_path,
            "embedded",
            DatabricksBindings(execution=StudioRecords, hooks=HOOKS),
            authorization=None,
            operations=DECLARED,
            may_call=MAY_CALL,
            source=source,
            people=ROSTER,
            stores={
                "stores": {**STORES, "components": ["audit", "permissions"]},
                "hooks": sorted(HOOKS),
                "batch_tables": BATCH_TABLES,
            },
        )
        await found.provision()
        with psycopg.connect(
            lakebase_fake.provisioning_dsn(database), autocommit=True
        ) as db:
            install_tables(
                db,
                tmp_path / "studio.umf.json",
                CONFIGURATION,
                PEOPLE,
                MEMBERSHIPS,
                APP,
            )
            grant_batch(db, APP)
        await approve(found)
        yield found


async def call(
    client: httpx.AsyncClient,
    person: str,
    operation: str,
    key: str | None = None,
    **inputs: str,
) -> tuple[int, dict[str, Any]]:
    mutation = operation in {"create_team", "register_app", "save_version"}
    chosen = str(uuid5(NAMESPACE_URL, key)) if key else str(uuid4())
    answer = await client.post(
        f"/api/operations/{operation}",
        headers=headers(person),
        json={"inputs": inputs, "key": chosen if mutation else None},
    )
    return answer.status_code, answer.json()


def document(app: str) -> str:
    return json.dumps({
        "umf": "0.10.0",
        "id": app,
        "vocabularies": {"umf.app": {"version": "0.1.0"}},
        "modules": [{"id": "app", "namespace": f"studio.{app}", "elements": []}],
    })


async def test_a_team_an_app_and_its_versions_as_each_person(place: Place) -> None:
    async with running(place.app()) as client:
        status, made = await call(client, ANA, "create_team", key="t", name="Platform")
        assert status == 200, made
        team = made["result"]["team"]
        _, again = await call(client, ANA, "create_team", key="t", name="Platform")
        assert again["result"] == {"team": team}, again
        status, made = await call(
            client, ANA, "register_app", team=team, name="Timesheets"
        )
        assert status == 200, made
        app = made["result"]["app"]
        status, saved = await call(
            client,
            ANA,
            "save_version",
            app=app,
            summary="first",
            document=document(app),
        )
        assert (status, saved["result"]["version"]) == (200, 1), saved
        second = {"app": app, "summary": "second", "document": document(app)}
        status, saved = await call(client, ANA, "save_version", key="k-2", **second)
        assert (status, saved["result"]["version"]) == (200, 2), saved
        status, again = await call(client, ANA, "save_version", key="k-2", **second)
        assert (status, again["result"]["version"]) == (200, 2), again

        status, bad = await call(
            client, ANA, "save_version", app=app, summary="x", document="{}"
        )
        assert (status, bad["code"]) == (400, "definition_invalid"), bad
        _, theirs = await call(client, BEN, "register_app", team=team, name="Not mine")
        assert (theirs["status"], theirs["code"]) == ("denied", "DENIED"), theirs
        _, theirs = await call(
            client, BEN, "save_version", app=app, summary="x", document=document(app)
        )
        assert (theirs["status"], theirs["code"]) == ("denied", "DENIED"), theirs
        _, outsider = await call(client, CAM, "create_team", name="Nope")
        assert outsider["status"] == "denied", outsider

        _, page = await call(client, ANA, "studio_page")
        assert page["result"]["apps"] == [
            {"id": app, "name": "Timesheets", "team": team, "owner": ANA, "version": 2}
        ]
        assert page["result"]["teams"][0]["members"] == [
            {"principal": ANA, "role": "admin"}
        ]
        _, empty = await call(client, BEN, "studio_page")
        assert (empty["result"]["teams"], empty["result"]["apps"]) == ([], [])

    stored = place.sql(
        "SELECT ver_number, ver_by, ver_sha256 = encode(sha256(convert_to(ver_document,"
        " 'UTF8')), 'hex') FROM studio_app.app_version ORDER BY 1"
    )
    assert stored == [("000001", "studio_ana", True), ("000002", "studio_ana", True)]
    audit = place.sql(
        "SELECT operation, status FROM batten_store.audit_events"
        " WHERE operation LIKE 'tables:batch:%' OR operation = 'create_team' ORDER BY seq"
    )
    made = [
        ("create_team", "started"),
        ("tables:batch:insert_member", "started"),
        ("tables:batch:insert_member", "ok"),
        ("create_team", "succeeded"),
    ]
    assert audit == [*made, *made, ("create_team", "denied")]
