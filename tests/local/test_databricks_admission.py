"""Admission by group on the Databricks host (SD-022), with a fake workspace and fake pins.

A person on no roster is let in while the workspace says they are in a group the operator
marked with `admit`. Nothing here ran against a workspace."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest
from batten.capabilities import PeopleError, Person
from batten.contracts import Actor, Observations, OperationCall, audit_facts
from batten.hosting.databricks import _deployment
from batten.hosting.databricks._admission import Door
from batten.hosting.databricks._deployment import Deployment, load
from batten.hosting.databricks._people import PinnedRoster
from batten.hosting.databricks.identity import DatabricksIdentities, Verified
from table_deployment import table_deployment
from test_databricks_groups import GROUP, hosted_worker
from test_databricks_identity import PERSON, TOKEN, app_for, call, headers
from test_databricks_jobs_deployment import SP, USER, build, identities

STORES: dict[str, object] = {
    "schema": "batten_store",
    "components": ["audit", "identity"],
    "sharesApplicationData": True,
}
ROLES: tuple[dict[str, object], ...] = (
    {"id": "run", "authorization": {"kind": "roles", "roles": ["worker"]}},
)
ADMITS = {"group": GROUP, "roles": ["worker"], "admit": True}
OTHER = "888"
ANA = Actor("user:ana@example.org", session="11@456")
NOBODY: dict[str, object] = {"identityBindings": [], "roles": []}
WINDOW = 60.0


@pytest.fixture(autouse=True)
def cohort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_deployment, "version", lambda _name: "0.1.0")


def deploy(
    path: Path,
    entries: object,
    people: dict[str, object] | None = None,
    **capabilities: object,
) -> Deployment:
    path.mkdir(exist_ok=True)
    given = {**(people or identities(service=False)), "groupRoles": entries}
    declared = {"stores": STORES, **capabilities}
    archive, directory, approval = build(
        path,
        None,
        given,
        {name: value for name, value in declared.items() if value is not None},
        ROLES,
    )
    return load(directory, archive, approval)


class Log:
    def __init__(self) -> None:
        self.frames: list[tuple[str, str, str]] = []
        self.groups: list[object] = []
        self.broken = False

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        if self.broken:
            raise RuntimeError("required durable capture unavailable")
        self.frames.append((actor.subject, operation, status))
        if operation == "identity:admitted":
            facts = audit_facts()
            assert facts is not None
            self.groups.append(facts.attributes["groups"])

    def reasons(self) -> list[str]:
        return [s for _, operation, s in self.frames if operation == "identity:refused"]

    def admitted(self) -> list[str]:
        return [
            who for who, operation, _ in self.frames if operation.endswith(":admitted")
        ]


class Pins:
    def __init__(self) -> None:
        self.held: dict[str, str] = {}
        self.broken = False

    async def admit(self, subject: str, user_id: str) -> bool:
        if self.broken:
            raise OSError("no route")
        return self.held.setdefault(subject, user_id) == user_id


class Place:
    """A host's identity, its gate and a workspace whose answers the test changes."""

    def __init__(self, deployment: Deployment) -> None:
        self.now, self.reads = 0.0, 0
        self.answers: dict[str, Verified | None] = {
            TOKEN: ("11", "ana@example.org", frozenset({GROUP, OTHER})),
        }
        self.log, self.pins = Log(), Pins()
        self.identity = DatabricksIdentities(
            deployment, self.verify, clock=lambda: self.now
        )
        self.identity.open_door(Door(self.pins, cast(Observations, self.log)))
        self.app, self.seen = app_for(self.identity, cast(Any, self.log))

    async def verify(self, token: str) -> Verified | None:
        self.reads += 1
        await asyncio.sleep(0)
        return self.answers.get(token)

    def groups(self, *groups: str, token: str = TOKEN) -> None:
        self.answers[token] = ("11", "ana@example.org", frozenset(groups))

    async def get(self, who: Actor = ANA, token: str | None = TOKEN) -> int:
        email, session = who.subject.removeprefix("user:"), who.session
        status, body = await call(self.app, headers(email, session, token))
        assert status == 200 or body == b'{"status":"denied","code":"denied"}'
        return status


@pytest.fixture
def place(tmp_path: Path) -> Place:
    return Place(deploy(tmp_path, [ADMITS], NOBODY))


async def test_a_member_of_an_admitting_group_is_admitted_without_being_named(
    place: Place, tmp_path: Path
) -> None:
    assert place.identity.people == {}  # the roster may be empty
    assert await place.get() == 200
    assert await place.identity.check(ANA, "run")
    assert await place.identity.check(ANA, "snapshot")
    assert not await place.identity.check(ANA, "undeclared")
    assert dict(place.identity.effective_people) == {
        ANA.subject: {
            "id": "11@456",
            "key": "workspace-user:11",
            "email": "ana@example.org",
            "name": "ana@example.org",
            "roles": ["worker"],
        }
    }
    assert place.log.frames == [(ANA.subject, "identity:admitted", "admitted")]
    assert place.log.groups == [GROUP]  # the admitting one, by id, and no other
    worker = hosted_worker(tmp_path, place.identity.effective_people)
    asked = OperationCall("run", {}, ANA, "k1")
    assert worker._accepts(asked)
    assert worker._receipt_identity(asked)[2:] == ["workspace-user:11", ["worker"]]


async def test_an_admission_is_recorded_once_for_each_read(place: Place) -> None:
    assert [await place.get() for _ in range(3)] == [200] * 3
    assert await asyncio.gather(*(place.get() for _ in range(3))) == [200] * 3
    assert place.reads == 1 and len(place.log.admitted()) == 1
    place.now = WINDOW
    assert await asyncio.gather(*(place.get() for _ in range(3))) == [200] * 3
    assert place.reads == 2 and len(place.log.admitted()) == 2


async def test_leaving_the_group_ends_access_within_the_window(place: Place) -> None:
    assert await place.get() == 200
    place.groups(OTHER)
    place.now = WINDOW - 1
    assert await place.get() == 200
    place.now = WINDOW
    assert await place.get() == 403
    assert not await place.identity.check(ANA, "run")
    assert place.log.reasons()[0] == "no_admitting_group"
    place.groups(GROUP)  # and joining again admits again
    place.now = 2 * WINDOW
    assert await place.get() == 200


async def test_nobody_is_admitted_by_a_group_the_operator_did_not_mark(
    tmp_path: Path,
) -> None:
    """A group that only grants roles lets nobody in, and the workspace is not even asked."""
    place = Place(deploy(tmp_path, [{"group": GROUP, "roles": ["worker"]}]))
    assert await place.get() == 403
    assert (place.log.reasons(), place.reads) == (["unknown"], 0)
    # With another group marked, they are asked about and still refused.
    both = [{"group": GROUP, "roles": ["worker"]}, {**ADMITS, "group": "999"}]
    place = Place(deploy(tmp_path / "both", both))
    assert await place.get() == 403
    assert (place.log.reasons(), place.reads) == (["no_admitting_group"], 1)
    assert place.pins.held == {}


async def test_every_refusal_is_the_same_outside_and_has_its_reason_in_the_record(
    tmp_path: Path,
) -> None:
    place = Place(deploy(tmp_path, [ADMITS]))
    ben = Actor("user:ben@example.org", "22@456")
    place.answers["wrong"] = ("22", "ben@example.org", frozenset({GROUP}))
    place.answers["no-groups"] = ("11", "ana@example.org")
    place.answers["outside"] = ("11", "ana@example.org", frozenset())

    async def refused(reason: str, who: Actor = ANA, token: str | None = TOKEN) -> None:
        assert await place.get(who, token) == 403, reason
        assert place.log.reasons()[-1] == reason

    await refused("unverified", token=None)
    await refused("unverified", token="unheard-of")
    await refused("unverified", token="wrong")  # somebody else's token
    await refused("unverified", token="no-groups")
    await refused("no_admitting_group", token="outside")
    await refused("malformed", Actor("user:ana@example.org", "ana"))
    await refused("malformed", Actor("user:a,b@example.org", "11@456"))
    # Their user id is on the roster under another login.
    await refused("mismatch", Actor("user:new@example.org", PERSON.session))
    await refused("mismatch", Actor(USER, "11@456"))  # the roster wins
    place.pins.broken = True
    await refused("pin_unavailable")
    place.pins.broken = False
    place.pins.held[ANA.subject] = "22"
    await refused("mismatch")
    assert place.log.admitted() == [] and place.seen == []
    place.pins.held.clear()
    place.log.broken = True  # no record, no admission
    assert await place.get() == 403
    place.log.broken = False
    assert await place.get() == 200
    assert not await place.identity.check(ben, "run")


async def test_nobody_is_admitted_before_the_stores_are_open_or_after_they_closed(
    place: Place,
) -> None:
    assert await place.get() == 200
    place.identity.open_door(None)
    assert not await place.identity.check(ANA, "run")
    assert await place.get() == 403
    assert place.log.reasons() == ["pin_unavailable"]


async def test_a_long_call_reads_again_with_the_token_it_holds(place: Place) -> None:
    """What `Host.invoke` asks after a provider that took longer than the window."""
    assert await place.get() == 200
    with place.identity.vault.hold(ANA, TOKEN) as end:
        place.now = 3 * WINDOW  # so long that the entry is gone too
        assert ANA.subject not in place.identity.effective_people
        assert await place.identity.check(ANA, "run")
        assert place.reads == 2 and len(place.log.admitted()) == 2
        place.groups(OTHER)
        assert await place.identity.check(ANA, "run")  # still within the window
        place.now += WINDOW
        assert not await place.identity.check(ANA, "run")
        assert place.log.frames[-1] == (
            ANA.subject,
            "identity:refused",
            "no_admitting_group",
        )
        place.groups(GROUP)
        place.now += WINDOW
        assert await place.identity.check(ANA, "run")
        end()
        place.now += WINDOW
        assert not await place.identity.check(ANA, "run")
        assert place.log.reasons()[-1] == "unverified"


async def test_the_worker_finds_the_entry_of_a_call_that_was_just_allowed(
    place: Place, tmp_path: Path
) -> None:
    worker = hosted_worker(tmp_path, place.identity.effective_people)
    asked = OperationCall("run", {}, ANA, "k1")
    assert await place.get() == 200
    place.now = WINDOW + 1  # `check` allowed it a moment ago
    assert worker._accepts(asked)
    assert worker._identity_input(asked)["identity"]["roles"] == ["worker"]
    assert not await place.identity.check(ANA, "run")  # the entry admits nobody
    place.now = 2 * WINDOW
    assert not worker._accepts(asked)


async def test_a_roster_person_keeps_a_group_role_in_a_long_call(
    tmp_path: Path,
) -> None:
    place = Place(deploy(tmp_path, [{"group": GROUP, "roles": ["worker"]}]))
    place.answers[TOKEN] = ("123", "person@example.org", frozenset({GROUP}))
    assert await place.get(PERSON) == 200
    with place.identity.vault.hold(PERSON, TOKEN):
        place.now = WINDOW
        assert await place.identity.check(PERSON, "run")
        assert place.reads == 2
        place.answers.clear()
        place.now = 2 * WINDOW
        assert not await place.identity.check(PERSON, "run")
        assert await place.identity.check(PERSON, "snapshot")  # still on the roster
        assert place.reads == 3  # a failed read is not repeated at every check
        place.now += 10
        await place.identity.check(PERSON, "run")
        assert place.reads == 4
    assert place.log.frames == []


NAMED = {"principal": ANA.subject, "subject": "11@456"}
MEMBER = {"role": "member", "principals": [ANA.subject]}


@pytest.mark.parametrize(
    ("entries", "more", "why"),
    [
        ([{**ADMITS, "admit": False}], {}, "group role assignment"),
        ([{**ADMITS, "admit": "yes"}], {}, "group role assignment"),
        ([{**ADMITS, "roles": []}], {}, "group role assignment"),
        ([ADMITS], {"stores": None}, "list audit and identity"),
        (
            [ADMITS],
            {"stores": {**STORES, "components": ["audit"]}},
            "audit and identity",
        ),
        ([ADMITS], {"stores": {**STORES, "components": ["identity"]}}, "audit and"),
        ([ADMITS], {"realtime": {"channels": []}}, "declares realtime"),
        ([ADMITS], {"agents": {"agents": []}}, "declares agents"),
        ([{"group": GROUP, "roles": ["worker"]}], {}, "explicit application users"),
    ],
)
def test_an_admission_the_host_could_not_serve_refuses_the_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entries: object,
    more: dict[str, object],
    why: str,
) -> None:
    monkeypatch.setattr(
        _deployment, "declared_settings", lambda extras, *_: dict.fromkeys(extras, {})
    )
    with pytest.raises(ValueError, match=why):
        deploy(tmp_path, entries, NOBODY, **more)


async def test_with_tables_a_group_admits_only_the_people_the_operator_added(
    tmp_path: Path,
) -> None:
    """Each person needs a database role there (SD-033). The host learns at start whom the
    operator added; before that, and for anybody else, the group admits nobody."""
    people = {**NOBODY, "groupRoles": [{**ADMITS, "roles": ["member"]}]}
    place = Place(
        table_deployment(tmp_path, people=people, stores={"stores": STORES})[0]
    )
    assert await place.get() == 403
    place.identity.admit_added({ANA.subject: "12"})
    assert await place.get() == 403
    place.identity.admit_added({ANA.subject: "11"})
    assert await place.get() == 200
    assert place.log.reasons() == ["not_added", "mismatch"]
    assert place.log.admitted() == [ANA.subject]


def test_a_roster_key_cannot_be_one_a_group_gives_somebody_else(tmp_path: Path) -> None:
    def people(key: str) -> dict[str, object]:
        return {"identityBindings": [{**NAMED, "key": key}], "roles": [MEMBER]}

    with pytest.raises(ValueError, match="another person"):
        deploy(tmp_path, [ADMITS], people("workspace-user:12"))
    deploy(tmp_path / "own", [ADMITS], people("workspace-user:11"))
    marked_nowhere = [{"group": GROUP, "roles": ["worker"]}]
    deploy(tmp_path / "off", marked_nowhere, people("workspace-user:12"))


def test_admission_needs_the_workspace_to_verify_tokens(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="need token verification"):
        DatabricksIdentities(deploy(tmp_path, [ADMITS]))


async def test_a_job_never_reads_somebody_a_group_may_admit_as_not_admitted(
    tmp_path: Path,
) -> None:
    roster = PinnedRoster(deploy(tmp_path, [ADMITS]))
    assert await roster.person(USER) == Person(USER, frozenset({"member"}), False)
    with pytest.raises(PeopleError) as refused:
        await roster.person(ANA.subject)
    assert refused.value.code == "not_known"
    for never in (SP, "user:nobody", "ana@example.org"):
        assert await roster.person(never) is None
    plain = PinnedRoster(
        deploy(tmp_path / "plain", [{"group": GROUP, "roles": ["worker"]}])
    )
    assert await plain.person(ANA.subject) is None


async def test_each_token_of_a_person_is_read_on_its_own(place: Place) -> None:
    """Somebody signed in twice is refused on each token within a window of its own read."""
    assert await place.get() == 200
    place.now = 50
    place.answers["second"] = place.answers[TOKEN]
    assert await place.get(token="second") == 200
    place.now = 55
    place.groups(OTHER)
    place.groups(OTHER, token="second")
    place.now = WINDOW + 1
    assert await place.get() == 403
    place.now = 109
    assert await place.get(token="second") == 200  # its read is from 50
    place.now = 110
    assert await place.get(token="second") == 403
    assert place.log.reasons() == ["no_admitting_group", "no_admitting_group"]


async def test_a_group_admits_only_from_the_workspace_of_the_roster(
    tmp_path: Path,
) -> None:
    """`Me` vouches for the user id, and the roster says which workspace this is."""
    place = Place(deploy(tmp_path, [ADMITS]))  # its roster is in workspace 456
    elsewhere = Actor(ANA.subject, "11@999")
    assert await place.get(elsewhere) == 403
    assert place.log.reasons() == ["mismatch"] and place.reads == 0
    assert await place.get() == 200


async def test_what_is_kept_about_people_seen_once_is_pruned(place: Place) -> None:
    for number in range(1100):
        token = f"t{number}"
        place.answers[token] = (
            str(number),
            f"p{number}@example.org",
            frozenset({GROUP}),
        )
        place.now = float(number)
        who = Actor(f"user:p{number}@example.org", f"{number}@456")
        assert await place.get(who, token) == 200
    # Only the reads of the last two windows are still of use.
    assert len(place.identity._groups) <= 1100 - 1024 + 2 * WINDOW + 1
