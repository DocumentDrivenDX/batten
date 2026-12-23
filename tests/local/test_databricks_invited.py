"""People admitted by invitation on the Databricks host (SD-034 slice 5a), with fakes only:
the in-memory store, a fabricated roster and no workspace."""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.capabilities import PeopleError, Person
from batten.contracts import Actor, Observations, OperationOutcome
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._invited import (
    InvitationsPlan,
    InvitedPeople,
    Served,
    invitations_binding,
    invitations_plan,
)
from batten.hosting.databricks._join import JOIN_PATH, SCRIPT_PATH
from batten.hosting.databricks._people import PinnedRoster
from batten.hosting.databricks.identity import DatabricksIdentities
from batten.invitations import (
    Admission,
    Allowance,
    InvitationError,
    Request,
    Scope,
    parse_declaration,
    plan,
    rules,
)
from batten.invitations import Person as Invitee
from batten.invitations.memory import MemoryStore
from batten.postgres.invitations import PostgresInvitations
from test_databricks_identity import JOBS_PLAN, ORIGIN, Log, app_for, headers
from test_databricks_jobs_deployment import POLICY, USER, build, identities

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
ROOM = Scope("room", "room-1")
DECLARED: dict[str, object] = {
    "invitable": {
        "guest": {"inviters": ["member"], "scopes": ["room"], "sharedLink": True},
        "reviewer": {"inviters": ["member"], "scopes": ["room"]},
    },
    "joinFields": {"reviewer": ["title"]},
    "joined": "grant_invited",
}
DECLARATION = parse_declaration(DECLARED)
ALLOWANCE = Allowance(timedelta(days=30), 50)
ANA = Actor("user:ana@example.org", session="11@456")
INVITER = Invitee(USER, "123", "person@example.org")


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


@pytest.fixture
def deployment(tmp_path: Path) -> Deployment:
    archive, directory, approval = build(tmp_path, None, identities(service=False))
    loaded = load(directory, archive, approval)
    return replace(loaded, invitations=InvitationsPlan(DECLARATION, ALLOWANCE))


async def invite(
    store: MemoryStore, role: str = "guest", email: str | None = None
) -> str:
    """A link into `ROOM`: one use for an address, two for a shared link."""
    uses = 2 if email is None else 1
    made = plan(
        rules(DECLARATION, ALLOWANCE),
        INVITER,
        frozenset({"member"}),
        Request(role, ROOM, timedelta(days=7), email, uses),
        NOW,
    )
    await store.add(made.invitation)
    return made.token


class Place:
    """An inviting host's identity behind the real gate, over the in-memory store."""

    def __init__(self, deployment: Deployment) -> None:
        self.now, self.log, self.store = 0.0, Log(), MemoryStore()
        self.identity = DatabricksIdentities(deployment, clock=lambda: self.now)
        self.door = InvitedPeople(
            self.store,
            cast(Observations, self.log),
            60.0,
            lambda: self.now,
            lambda: NOW,
        )
        self.identity.invited = self.door
        self.app, self.seen = app_for(self.identity, self.log)
        self.ran: list[Admission] = []
        self.failing = False

        async def runner(admission: Admission) -> OperationOutcome:
            self.ran.append(admission)
            status = "failed" if self.failing else "succeeded"
            return OperationOutcome(
                status, "", {}, "joined_refused" if self.failing else None
            )

        self.door.runner = runner

    async def invite(self, role: str = "guest", email: str | None = None) -> str:
        return await invite(self.store, role, email)

    def rows(self, operation: str) -> list[str]:
        return [s for _, o, s, _ in self.log.frames if o == operation]


async def nobody(actor: Actor) -> None:
    return None


def as_ana(origin: str | None = None) -> list[tuple[bytes, bytes]]:
    return headers("ana@example.org", "11@456", origin=origin)


async def send(
    app: Any,
    pairs: list[tuple[bytes, bytes]],
    path: str = "/",
    method: str = "GET",
    body: object = None,
) -> tuple[int, bytes, dict[bytes, bytes]]:
    sent: list[MutableMapping[str, Any]] = []
    raw = b"" if body is None else json.dumps(body).encode()

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": raw, "more_body": False}

    async def sending(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [*pairs, (b"content-type", b"application/json")],
            "server": ("testserver", 443),
            "client": ("203.0.113.9", 1234),
        },
        receive,
        sending,
    )
    start = next(m for m in sent if m["type"] == "http.response.start")
    found = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    return start["status"], found, dict(start["headers"])


async def test_a_person_joins_by_the_link_and_is_then_admitted(
    deployment: Deployment,
) -> None:
    place = Place(deployment)
    token = await place.invite()
    assert (await send(place.app, as_ana()))[0] == 403
    status, _, _ = await send(
        place.app, as_ana(ORIGIN), JOIN_PATH, "POST", {"token": token, "fields": {}}
    )
    assert status == 200
    status, _, _ = await send(place.app, as_ana())
    assert status == 200 and place.seen[-1]["credential"] is None
    [started, done] = place.rows("identity:admitted")
    invitation = token.split(".")[0]
    assert started == f"started invitation={invitation}"
    assert done.startswith("ok person=invited:") and "role=guest" in done
    assert "scope=room:room-1 new=true" in done and token not in done
    [admission] = place.ran
    assert (admission.role, admission.scope) == ("guest", ROOM)
    assert token.encode() not in json.dumps(place.log.frames).encode()


async def test_joined_runs_once_and_again_after_it_failed(
    deployment: Deployment, caplog: pytest.LogCaptureFixture
) -> None:
    place = Place(deployment)
    token = await place.invite()
    place.failing = True
    await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", {"token": token})
    with caplog.at_level("WARNING", "batten.hosting.databricks"):
        await send(place.app, as_ana())
    assert len(place.ran) == 1
    assert "joined ended failed (joined_refused)" in caplog.text
    assert token not in caplog.text and "ana" not in caplog.text
    place.failing, place.now = False, 121.0
    await send(place.app, as_ana())
    place.now = 242.0
    await send(place.app, as_ana())
    assert len(place.ran) == 2


@pytest.mark.parametrize(
    ("pairs", "body", "reason"),
    [
        (as_ana(), {"token": "x"}, "origin"),
        (as_ana("https://elsewhere.example.org"), {"token": "x"}, "origin"),
        (headers("ana@example.org", "11@456", host="other.example.org"), None, "host"),
        (headers(None, None), None, "absent"),
    ],
)
async def test_a_join_without_the_app_headers_is_refused_before_the_door(
    deployment: Deployment,
    pairs: list[tuple[bytes, bytes]],
    body: object,
    reason: str,
) -> None:
    place = Place(deployment)
    status, said, _ = await send(place.app, pairs, JOIN_PATH, "POST", body)
    assert status == 403 and said == b'{"status":"denied","code":"denied"}'
    assert place.rows("identity:refused") == [reason]
    assert place.rows("identity:admitted") == []


@pytest.mark.parametrize(
    "body",
    [
        {"token": "0" * 32 + "." + "A" * 43},
        {"token": 7},
        {"token": "garbage"},
        ["not", "an", "object"],
        None,
    ],
)
async def test_a_bad_token_is_refused_uniformly_before_the_door(
    deployment: Deployment, body: object
) -> None:
    place = Place(deployment)
    status, said, _ = await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body)
    assert status == 403 and said == b'{"status":"denied","code":"denied"}'
    assert place.rows("identity:refused") == ["invitation_unknown"]
    assert place.rows("identity:admitted") == []
    assert (await send(place.app, as_ana()))[0] == 403


async def test_a_role_with_join_fields_needs_them(deployment: Deployment) -> None:
    place = Place(deployment)
    token = await place.invite("reviewer", "ana@example.org")
    body = {"token": token, "fields": {}}
    assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0] == 403
    assert place.rows("identity:admitted")[-1].startswith("fields_invalid ")
    body = {"token": token, "fields": {"title": "Reviewer"}}
    assert (await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", body))[0] == 200


async def test_a_roster_person_cannot_join_until_merging_is_built(
    deployment: Deployment,
) -> None:
    place = Place(deployment)
    token = await place.invite()
    body = {"token": token}
    status, _, _ = await send(
        place.app, headers(origin=ORIGIN), JOIN_PATH, "POST", body
    )
    assert status == 403
    assert place.rows("identity:admitted")[-1].startswith("on_roster ")


async def test_the_join_page_and_script_load_nothing_from_elsewhere(
    deployment: Deployment,
) -> None:
    place = Place(deployment)
    status, page, sent = await send(place.app, as_ana(), JOIN_PATH)
    assert status == 200 and sent[b"cache-control"] == b"no-store"
    assert b'<script src="/_batten/join.js" defer></script>' in page
    assert b"http" not in page
    status, script, sent = await send(place.app, as_ana(), SCRIPT_PATH)
    assert status == 200 and sent[b"content-type"].startswith(b"text/javascript")
    assert b"replaceState" in script and b"Open the link in your email again" in script
    assert b"http" not in script
    assert (await send(place.app, as_ana(), "/_batten/other"))[0] == 403


async def test_without_the_door_the_join_path_is_an_ordinary_path(
    deployment: Deployment,
) -> None:
    place = Place(deployment)
    place.identity.invited = None
    status, _, _ = await send(place.app, as_ana(), JOIN_PATH)
    assert status == 403 and place.rows("identity:refused") == ["admitted_unavailable"]


async def test_a_removed_person_is_refused_after_the_next_read(
    deployment: Deployment,
) -> None:
    place = Place(deployment)
    token = await place.invite()
    await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", {"token": token})
    assert (await send(place.app, as_ana()))[0] == 200
    [admission] = place.ran
    await place.store.remove(admission.person_id, ROOM, NOW)
    assert (await send(place.app, as_ana()))[0] == 200
    place.now = 121.0
    assert (await send(place.app, as_ana()))[0] == 403
    assert place.rows("identity:refused")[-1] == "not_invited"


async def test_a_store_that_fails_refuses_that_person_only(
    deployment: Deployment, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = Place(deployment)

    async def broken(user_id: str) -> tuple[Admission, ...]:
        raise OSError("no route")

    monkeypatch.setattr(place.store, "admissions", broken)
    assert (await send(place.app, as_ana()))[0] == 403
    assert place.rows("identity:refused") == ["admitted_unavailable"]
    assert (await send(place.app, headers()))[0] == 200


async def test_an_invited_person_is_known_to_context_person(
    deployment: Deployment,
) -> None:
    place = Place(deployment)
    token = await place.invite()
    await send(place.app, as_ana(ORIGIN), JOIN_PATH, "POST", {"token": token})
    await send(place.app, as_ana())
    people = place.identity.effective_people
    roster = PinnedRoster(deployment, Served(nobody, place.door.held.entry))
    assert await roster.person(ANA.subject) == Person(
        ANA.subject, frozenset({"guest"}), True
    )
    assert people[ANA.subject]["key"].startswith("invited:")
    assert place.identity.groups(ANA) == frozenset()
    with pytest.raises(PeopleError, match="not_known"):
        await roster.person("user:ben@example.org")


def release(**given: object) -> Any:
    joined = SimpleNamespace(
        id="grant_invited", mutation=True, resource=None, person_only=False
    )
    found: dict[str, object] = {
        "roles": frozenset({"member", "guest", "reviewer"}),
        "operations": (joined,),
        "entitlements": SimpleNamespace(kinds={"room": None}, actions={"invite"}),
        "jobs": frozenset({"grant_invited"}),
    }
    return SimpleNamespace(**{**found, **given})


STORES: Any = SimpleNamespace(components=("audit", "identity"))
ON = {"invitations": {"enabled": True, "maxLifetimeDays": 30, "maxUses": 50}}


def test_the_start_takes_a_matching_declaration_and_the_allowance() -> None:
    settings = {"invitations": DECLARED}
    found = invitations_plan(settings, ON, release(), STORES, False, True)
    assert found == InvitationsPlan(DECLARATION, ALLOWANCE)
    off = invitations_plan(settings, {}, release(), None, True, False)
    assert off == InvitationsPlan(DECLARATION, None)
    assert invitations_plan({}, {}, release(), None, False, False) is None


@pytest.mark.parametrize(
    ("settings", "given", "stores", "tables", "jobs", "match"),
    [
        ({}, release(), STORES, False, True, "needs a release that declares"),
        (None, release(entitlements=None), STORES, False, True, "entitlements"),
        (None, release(roles=frozenset({"member"})), STORES, False, True, "roles"),
        (None, release(operations=()), STORES, False, True, "joined"),
        (None, release(), STORES, True, True, "UMF tables"),
        (None, release(), None, False, True, "audit and identity"),
        (
            None,
            release(),
            SimpleNamespace(components=("audit",)),
            False,
            True,
            "audit and identity",
        ),
        (None, release(), STORES, False, False, "jobs service principal"),
        (None, release(jobs=frozenset()), STORES, False, True, "job: true"),
    ],
)
def test_the_start_is_refused_where_invitations_could_not_be_kept(
    settings: dict[str, object] | None,
    given: Any,
    stores: Any,
    tables: bool,
    jobs: bool,
    match: str,
) -> None:
    declared = {"invitations": DECLARED} if settings is None else settings
    with pytest.raises((ValueError, InvitationError), match=match):
        invitations_plan(declared, ON, given, stores, tables, jobs)


async def test_the_binding_is_off_or_in_the_stores_schema() -> None:
    from batten.capabilities.compose import LateGate

    off = invitations_binding(
        InvitationsPlan(DECLARATION, None), "app", None, LateGate(), None
    )
    assert off is not None and off.allowance is None
    with pytest.raises(InvitationError, match="not_enabled"):
        await off.store.get("0" * 32)
    assert await off.caller(ANA) is None
    decided = await off.entitlements.decide(ANA, "invite", "room", "room-1")
    assert decided.reason == "entitlement_unavailable"
    assert invitations_binding(None, "app", None, LateGate(), None) is None
    with pytest.raises(ValueError, match="stores binding"):
        invitations_binding(
            InvitationsPlan(DECLARATION, ALLOWANCE), "app", None, LateGate(), None
        )
    source = SimpleNamespace(settings=SimpleNamespace(schema="s"))
    family = cast(Any, SimpleNamespace(source=source))
    allowed = InvitationsPlan(DECLARATION, ALLOWANCE)
    on = invitations_binding(allowed, "app", family, LateGate(), None)
    assert on is not None and isinstance(on.store, PostgresInvitations)


async def test_the_jobs_principal_may_run_joined_only_where_invitations_are_allowed(
    tmp_path: Path,
) -> None:
    actions: tuple[dict[str, object], ...] = (
        {"id": "submit", "authorization": POLICY},
        {"id": "grant_invited", "authorization": POLICY},
    )
    archive, directory, approval = build(
        tmp_path, JOBS_PLAN, identities(), actions=actions
    )
    loaded = load(directory, archive, approval)
    allowed = replace(loaded, invitations=InvitationsPlan(DECLARATION, ALLOWANCE))
    off = replace(loaded, invitations=InvitationsPlan(DECLARATION, None))
    on, closed = DatabricksIdentities(allowed), DatabricksIdentities(off)
    assert await on.check(on.batch_actor(), "grant_invited")
    assert not await closed.check(closed.batch_actor(), "grant_invited")
    assert await closed.check(closed.batch_actor(), "submit")
    roles = {"kind": "roles", "profile": "p", "roles": ["member"]}
    actions = (actions[0], {"id": "grant_invited", "authorization": roles})
    (tmp_path / "member").mkdir()
    archive, directory, approval = build(
        tmp_path / "member", JOBS_PLAN, identities(), actions=actions
    )
    held = replace(
        load(directory, archive, approval),
        invitations=InvitationsPlan(DECLARATION, ALLOWANCE),
    )
    with pytest.raises(ValueError, match="may not call `joined`"):
        DatabricksIdentities(held)
    DatabricksIdentities(replace(held, invitations=InvitationsPlan(DECLARATION, None)))
