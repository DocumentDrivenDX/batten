"""The invited door beside the group door, and the bounds of a join's record (SD-034 5.2 and
5.6), on the Databricks host with fakes only: a fabricated workspace, pins and store."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.contracts import Actor, Observations, OperationOutcome
from batten.entitlements import EntitlementRow, Entitlements, parse_entitlements
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._invited import (
    ATTEMPTS,
    InvitationsPlan,
    InvitedPeople,
)
from batten.hosting.databricks._join import JOIN_PATH
from batten.hosting.databricks._stage import ServedApplication, entitlement_source
from batten.invitations import Join, Person
from batten.invitations.memory import MemoryStore
from batten.postgres.invitations import PostgresInvitations
from test_databricks_admission import ADMITS, ANA, NOBODY, OTHER, WINDOW, Place, deploy
from test_databricks_groups import GROUP
from test_databricks_identity import ORIGIN, Log
from test_databricks_invited import (
    ALLOWANCE,
    DECLARATION,
    NOW,
    as_ana,
    invite,
    send,
)
from test_databricks_invited import Place as Invited
from test_databricks_jobs_deployment import build, identities


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


@pytest.fixture
def deployment(tmp_path: Path) -> Deployment:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    loaded = load(directory, archive, approval)
    return replace(loaded, invitations=InvitationsPlan(DECLARATION, ALLOWANCE))


class Doors(Place):
    """A host whose admitting group and invitations both admit people off the roster."""

    def __init__(self, deployment: Deployment) -> None:
        super().__init__(
            replace(deployment, invitations=InvitationsPlan(DECLARATION, ALLOWANCE))
        )
        self.store, self.joined = MemoryStore(), Log()
        self.door = InvitedPeople(
            self.store,
            cast(Observations, self.joined),
            WINDOW,
            lambda: self.now,
            lambda: NOW,
        )
        self.identity.invited = self.door

    async def join(self, token: str, fields: dict[str, str] | None = None) -> int:
        body = {"token": token, "fields": fields or {}}
        return (await send(self.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0]

    def joins(self) -> list[str]:
        return [s for _, o, s, _ in self.joined.frames if o == "identity:admitted"]

    def key(self) -> str:
        return str(self.identity.effective_people[ANA.subject]["key"])


@pytest.fixture
def doors(tmp_path: Path) -> Doors:
    return Doors(
        deploy(tmp_path, [ADMITS, {"group": OTHER, "roles": ["worker"]}], NOBODY)
    )


async def test_a_member_of_an_admitting_group_not_read_lately_cannot_join(
    doors: Doors,
) -> None:
    token = await invite(doors.store)
    assert doors.reads == 0 and doors.identity.guests.entry(ANA.subject) is None
    assert await doors.join(token) == 403
    assert doors.joins()[-1].startswith("on_roster invitation=")
    assert await doors.store.admissions("11") == ()
    assert await doors.get() == 200 and doors.key() == "workspace-user:11"
    doors.now = 3 * WINDOW
    assert await doors.join(token) == 403 and doors.reads == 2
    assert await doors.store.admissions("11") == ()


async def test_somebody_no_admitting_group_holds_falls_through_to_their_invitation(
    doors: Doors,
) -> None:
    doors.groups(OTHER)
    token = await invite(doors.store)
    assert await doors.join(token) == 200
    assert await doors.get() == 200 and doors.key().startswith("invited:")
    assert doors.identity.groups(ANA) == frozenset()
    assert not await doors.identity.check(ANA, "run")


async def test_a_group_read_that_fails_refuses_the_join_before_the_door(
    doors: Doors,
) -> None:
    token = await invite(doors.store)
    doors.answers.clear()
    assert await doors.join(token) == 403
    assert doors.log.reasons() == ["unverified"] and doors.joins() == []
    assert await doors.store.admissions("11") == ()


async def test_a_refusal_by_the_group_door_is_not_passed_on_to_invitations(
    doors: Doors,
) -> None:
    doors.groups(OTHER)
    assert await doors.join(await invite(doors.store)) == 200
    assert await doors.get() == 200
    doors.groups(GROUP)
    doors.pins.broken = True
    doors.now = 3 * WINDOW
    assert await doors.get() == 403
    assert doors.log.reasons()[-1] == "pin_unavailable"


async def test_the_roles_are_those_of_every_live_admission_and_no_group(
    doors: Doors,
) -> None:
    doors.groups(OTHER)
    assert await doors.join(await invite(doors.store)) == 200
    reviewing = await invite(doors.store, "reviewer", "ana@example.org")
    assert await doors.join(reviewing, {"title": "Reviewer"}) == 200
    assert await doors.get() == 200
    entry = doors.identity.effective_people[ANA.subject]
    assert entry["roles"] == ["guest", "reviewer"]
    assert not await doors.identity.check(ANA, "run")


async def test_bad_join_posts_fill_the_record_no_faster_than_other_refusals(
    deployment: Deployment,
) -> None:
    place = Invited(deployment)
    for n in range(200):
        body = {"token": f"{n:032x}." + "A" * 43}
        assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[
            0
        ] == 403
    assert len(place.rows("identity:refused")) == 10
    assert place.rows("identity:admitted") == []


async def test_one_person_may_try_a_good_link_only_so_often(
    deployment: Deployment,
) -> None:
    place = Invited(deployment)
    token = await place.invite("reviewer", "ana@example.org")
    body = {"token": token, "fields": {}}
    for _ in range(50):
        await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body)
    assert len(place.rows("identity:admitted")) == 2 * ATTEMPTS
    assert set(place.rows("identity:refused")) == {"join_limited"}
    place.now = 61.0
    body["fields"] = {"title": "Reviewer"}
    assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0] == 200


class Failing(Log):
    """An audit log that cannot write rows whose status starts with `failing`."""

    failing = "-"

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if operation == "identity:admitted" and status.startswith(self.failing):
            raise OSError("audit unavailable")
        await super().capture(actor, operation, invocation, status, mutation)


@pytest.mark.parametrize("failing", ["started", "ok person="])
async def test_a_join_whose_record_cannot_be_written_keeps_nothing(
    deployment: Deployment, failing: str
) -> None:
    place = Invited(deployment)
    log = Failing()
    log.failing = failing
    place.door = InvitedPeople(
        place.store, cast(Observations, log), 60.0, lambda: place.now, lambda: NOW
    )
    place.identity.invited = place.door
    token = await place.invite(email="ana@example.org")
    body = {"token": token}
    assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0] == 403
    assert await place.door.join(ANA, token, {}, False) == "audit_unavailable"
    assert await place.store.admissions("11") == ()
    assert (await send(place.app, as_ana()))[0] == 403
    log.failing = "-"
    assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0] == 200
    assert len(await place.store.admissions("11")) == 1
    assert (await send(place.app, as_ana()))[0] == 200


async def test_a_wrong_secret_is_refused_before_the_door_and_not_counted(
    deployment: Deployment,
) -> None:
    place = Invited(deployment)
    token = await place.invite(email="ana@example.org")
    wrong = token.split(".")[0] + "." + "A" * 43
    for _ in range(2 * ATTEMPTS):
        body = {"token": wrong}
        assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[
            0
        ] == 403
    assert set(place.rows("identity:refused")) == {"invitation_unknown"}
    assert place.rows("identity:admitted") == []
    body = {"token": token}
    assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0] == 200


async def test_a_join_with_a_record_is_never_retried_by_the_postgresql_store() -> None:
    asked: list[bool] = []

    async def run(work: object, *, retry: bool = True) -> object:
        asked.append(retry)
        raise OSError("not reached")

    source = SimpleNamespace(settings=SimpleNamespace(schema="s"), run=run)
    store = PostgresInvitations(cast(Any, source), "app")
    token = "0" * 32 + "." + "A" * 43
    who = Person(ANA.subject, "11", "ana@example.org")

    async def record(joined: object) -> None:
        return None

    for recorded in (None, record):
        with pytest.raises(OSError):
            await store.join(Join(token, who, NOW, recorded=recorded))
    assert asked == [True, False]


ROOMS = parse_entitlements({"kinds": [{"id": "room"}], "actions": ["enter", "invite"]})


class Rows:
    """The application's entitlement rows, and the tables that read them."""

    batch = None

    def __init__(self, *rows: EntitlementRow) -> None:
        self.rows = list(rows)

    async def entitlement_rows(
        self, table: str, subjects: Collection[str], ids: Collection[str]
    ) -> list[EntitlementRow]:
        return self.rows


def room(subject: str, id: str) -> EntitlementRow:
    return EntitlementRow("person", subject, "enter", "room", id, "allow")


async def test_an_invited_person_is_decided_under_their_permanent_id(
    doors: Doors,
) -> None:
    """SD-034 5.4: the row `joined` writes for the permanent id admits them to the invited
    room only, and a row for the address they signed in with counts for nothing."""
    doors.groups(OTHER)
    assert await doors.join(await invite(doors.store)) == 200
    assert await doors.get() == 200
    key = doors.key()
    rows = Rows(room(key, "room-1"), room(ANA.subject, "room-2"))
    served = ServedApplication(cast(Any, rows), cast(Any, None), ROOMS)
    deployment = cast(Deployment, SimpleNamespace(entitlements=ROOMS))
    found = entitlement_source(deployment, served, doors.identity)
    assert found is not None

    async def resolve(call: object) -> OperationOutcome:
        raise AssertionError("no kind here resolves")

    decided = Entitlements(found, {}, resolve)
    assert (await decided.decide(ANA, "enter", "room", "room-1")).allowed
    other = await decided.decide(ANA, "enter", "room", "room-2")
    assert other.reason == "not_entitled"
    assert found.person(Actor("user:bo@example.org")) == "user:bo@example.org"
    doors.identity.invited = None
    assert found.person(ANA) == ANA.subject
