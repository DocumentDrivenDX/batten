from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2 as httpx
import psycopg
import pytest
from approval_desk.operations import DECLARED, ENTITLEMENTS, ApprovalOperations
from batten.capabilities import Hook
from batten.contracts import (
    Actor,
    InstalledPerson,
    Operation,
    OperationCall,
    OperationOutcome,
    Selection,
)
from batten.hosting.databricks import _deployment, _serving
from batten.hosting.databricks.embedded import DatabricksBindings
from batten.runtime import Host
from batten.tables import TablePort
from batten.testing import FakeWorkspace, Me
from batten.umf_postgres.local.tables import grant_batch
from hosted_fixtures import lakebase_fake
from lakebase_fake import APP, LakebaseFake
from table_deployment import ANA, BEN, CAM, PEOPLE, SUBJECTS, headers
from test_served_tables import STORES, Place, install, running

pytestmark = pytest.mark.integration

OPERATIONS = (
    *DECLARED,
    Operation("edit_request", False),
    Operation("forgotten", False),
    Operation("forgotten_change", True),
)
MAY_CALL = {
    "list": ["member"],
    "get": ["member"],
    "locate": ["member"],
    "submit": ["member"],
    "decide": ["reviewer"],
    "edit_request": ["member"],
    "forgotten": ["member"],
    "forgotten_change": ["member"],
}


class Desk(ApprovalOperations):
    made: list[Desk] = []

    def __init__(
        self, tables: TablePort, subjects: Mapping[str, InstalledPerson]
    ) -> None:
        super().__init__(tables, subjects)
        self.seen: list[str] = []
        self.made.append(self)

    async def invoke(
        self, call: OperationCall, page_size: int | None = None
    ) -> OperationOutcome:
        self.seen.append(call.operation)
        if call.operation == "edit_request":
            return OperationOutcome("succeeded", "", {"answered_by": "application"})
        if call.operation.startswith("forgotten"):
            raise KeyError(call.operation)
        return await super().invoke(call, page_size)


async def shout(
    call: OperationCall, _context: object, proceed: Any
) -> OperationOutcome:
    return await proceed({"title": f"{call.inputs['title']}!"})


HOOKS: dict[str, Hook] = {"submit": shout}


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "installed", _deployment.locked)
    monkeypatch.setattr(Desk, "made", [])


@pytest.fixture
def hosts(monkeypatch: pytest.MonkeyPatch) -> list[Host]:
    found: list[Host] = []

    def create(*given: Any) -> Host:
        found.append(_create(*given))
        return found[-1]

    _create = _serving.create_host
    monkeypatch.setattr(_serving, "create_host", create)
    return found


@pytest.fixture(params=["standalone", "embedded"])
async def place(
    request: pytest.FixtureRequest, lakebase_fake: LakebaseFake, tmp_path: Path
) -> AsyncGenerator[Place, None]:
    people = {
        person: Me(
            SUBJECTS[person].split("@")[0],
            person.removeprefix("user:"),
            {"reviewers": "reviewers"} if person == BEN else {},
        )
        for person in SUBJECTS
    }
    with lakebase_fake.database() as database, FakeWorkspace(people=people) as ws:
        found = Place(
            lakebase_fake,
            database,
            tmp_path,
            request.param,
            DatabricksBindings(execution=Desk, hooks=HOOKS),
            workspace,
            ws,
            authorization=None,
            operations=OPERATIONS,
            may_call=MAY_CALL,
            entitlements=ENTITLEMENTS,
            stores={"stores": STORES, "messaging": [], "hooks": ["submit"]},
        )
        await found.provision()
        install(lakebase_fake, database)
        with psycopg.connect(
            lakebase_fake.provisioning_dsn(database), autocommit=True
        ) as db:
            grant_batch(db, APP)
        yield found


async def workspace(token: str) -> tuple[str, str, frozenset[str]]:
    groups = frozenset({"reviewers"}) if token == BEN else frozenset[str]()
    return SUBJECTS[token].split("@")[0], token.removeprefix("user:"), groups


async def call(
    client: httpx.AsyncClient, person: str, operation: str, **inputs: str
) -> tuple[int, dict[str, Any]]:
    answer = await client.post(
        f"/api/operations/{operation}",
        headers={**headers(person), "x-forwarded-access-token": person},
        json={"inputs": inputs, "key": str(uuid4()) if inputs else None},
    )
    return answer.status_code, answer.json()


async def rows(client: httpx.AsyncClient, person: str) -> list[dict[str, str]]:
    status, found = await call(client, person, "list")
    assert status == 200, found
    return found["result"]["rows"]


async def test_people_call_the_applications_own_code(place: Place) -> None:
    async with running(place.app()) as client:
        status, made = await call(client, ANA, "submit", title="laptop")
        assert (status, made["status"]) == (200, "succeeded"), made
        (row,) = await rows(client, ANA)
        assert (row["title"], row["owner"], row["state"]) == ("laptop!", ANA, "pending")
        assert await rows(client, CAM) == []

        decision = {
            "id": row["id"],
            "revision": row["revision"],
            "decision": "approved",
        }
        status, refused = await call(client, ANA, "decide", **decision)
        assert (status, refused["code"]) == (403, "denied")
        assert "decide" not in Desk.made[0].seen
        status, decided = await call(client, BEN, "decide", **decision)
        assert (status, decided["status"]) == (200, "succeeded"), decided
        (row,) = await rows(client, ANA)
        assert (row["state"], row["decided_by"]) == ("approved", BEN)
        edited = {"id": row["id"], "title": "x", "revision": row["revision"]}
        assert (await call(client, BEN, "edit", **edited))[0] == 403
        assert (await call(client, ANA, "forgotten"))[1]["status"] == "unavailable"
        _, changed = await call(client, ANA, "forgotten_change", title="x")
        assert changed["status"] == "uncertain"
    (desk,) = Desk.made
    assert {r: p.login for r, p in desk.people.items()} == {
        role: person for person, role in PEOPLE.items()
    }
    record = place.sql(
        "SELECT operation, status FROM batten_store.audit_events"
        " WHERE operation IN ('submit', 'decide') ORDER BY seq"
    )
    assert record == [
        ("submit", "started"),
        ("submit", "succeeded"),
        ("decide", "denied"),
        ("decide", "started"),
        ("decide", "succeeded"),
    ]


async def test_rows_say_which_record_a_person_may_decide(place: Place) -> None:
    """CONTRACT-035 on a release without a worker."""

    def grant(subject: str, request: str, effect: str) -> None:
        place.sql(
            "INSERT INTO approval_app.entitlements (id, subject_kind, subject, action,"
            " resource_kind, resource_id, effect) VALUES (gen_random_uuid()::text,"
            f" 'person', 'workspace-user:{SUBJECTS[subject].split('@')[0]}',"
            f" 'decide', 'request', '{request}', '{effect}')"
            " RETURNING 1"
        )

    async with running(place.app()) as client:
        for title in ("one", "two"):
            assert (await call(client, ANA, "submit", title=title))[0] == 200
        first, second = await rows(client, ANA)

        async def decide(person: str, row: dict[str, str]) -> tuple[int, str | None]:
            given = {"id": row["id"], "revision": row["revision"]}
            status, found = await call(
                client, person, "decide", **given, decision="approved"
            )
            return status, found["code"]

        grant(BEN, first["id"], "deny")
        assert await decide(BEN, first) == (403, "excluded")
        assert await decide(BEN, {"id": "absent", "revision": "1"}) == (
            403,
            "not_entitled",
        )
        assert "decide" not in Desk.made[0].seen
        assert await decide(BEN, second) == (200, None)
        status, found = await call(
            client, BEN, "decide", revision="1", decision="approved"
        )
        assert (status, found["code"]) == (400, "resource_required")
        place.sql(
            "DELETE FROM approval_app.entitlements WHERE subject_kind = 'group' RETURNING 1"
        )
        assert (await call(client, CAM, "submit", title="three"))[0] == 200
        (third,) = [r for r in await rows(client, CAM)]
        assert await decide(BEN, third) == (403, "not_entitled")
        grant(BEN, third["id"], "allow")
        assert await decide(BEN, third) == (200, None)
    record = place.sql(
        "SELECT DISTINCT operation FROM batten_store.audit_events WHERE operation = 'locate'"
    )
    assert record == [("locate",)]


async def test_a_release_whose_rows_cannot_be_read_does_not_start(place: Place) -> None:
    place.sql("SELECT 1; ALTER TABLE approval_app.entitlements RENAME TO elsewhere")
    with pytest.raises(ValueError, match="has no record entitlements"):
        async with running(place.app()):
            pytest.fail("the host started")
    with psycopg.connect(
        place.fake.provisioning_dsn(place.database), autocommit=True
    ) as db:
        db.execute("REVOKE approval_batch FROM batten_app_login")
    with pytest.raises(ValueError, match="--grant-batch"):
        async with running(place.app()):
            pytest.fail("the host started")


async def test_a_table_command_is_not_an_operation(
    place: Place, hosts: list[Host]
) -> None:
    async with running(place.app()) as client:
        status, found = await call(client, ANA, "edit_request")
        assert (status, found["result"]) == (200, {"answered_by": "application"})
        refusals = [
            await call(client, BEN, name)
            for name in (
                "unknown",
                "list_requests",
                "tables.list_requests",
                "tables.decide_request",
                "tables.unknown",
            )
        ]
        assert [(s, f["status"], f["code"]) for s, f in refusals] == [
            (403, "denied", "not_admitted")
        ] * 5
        ben = Actor(BEN, session=SUBJECTS[BEN])
        for selection in (None, Selection("connection", first=1)):
            outcome = await hosts[0].invoke(
                OperationCall("list_requests", {}, ben), selection=selection
            )
            assert (outcome.status, outcome.code) == ("denied", "not_admitted")
    assert Desk.made[0].seen == ["edit_request"]


async def test_code_that_cannot_be_built_stops_the_start(place: Place) -> None:
    def broken(_tables: TablePort, _subjects: Mapping[str, InstalledPerson]) -> Desk:
        raise LookupError("fabricated")

    place.bindings = DatabricksBindings(execution=broken, hooks=HOOKS)
    with pytest.raises(LookupError, match="fabricated"):
        async with running(place.app()):
            pytest.fail("the host started")


__all__ = ["lakebase_fake"]
