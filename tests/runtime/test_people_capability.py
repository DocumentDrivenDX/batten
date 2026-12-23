"""`context.person`: who may ask, what the answers mean and what the audit says."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from batten.asgi import LocalIdentities
from batten.capabilities import (
    HostCapabilities,
    PeopleBindingConfig,
    PeopleError,
    PermissionBindingConfig,
    Person,
    permission_drafts,
)
from batten.capabilities._people import parse_people
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.permissions import Approver, Ledger, MemoryStore, PermissionsError, Policy

SETTINGS: dict[str, object] = {"people": {"operations": ["read"]}}
FRAME = "people:read:roster"
ALEX = Person("alex", frozenset({"member"}), True)
OPS = Approver("ops", frozenset({"operator"}))


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((operation, status, mutation))


class Roster:
    def __init__(self, *people: Person):
        self.people, self.asked, self.down = {p.subject: p for p in people}, [], False

    async def person(self, subject):
        self.asked.append(subject)
        if self.down:
            raise OSError("roster of alex is down")
        return self.people.get(subject)


def build(settings=SETTINGS, kind: Any = "batch", **extra: Any):
    gate, capture, roster = Gate(), Capture(), Roster(ALEX)
    caps = HostCapabilities(
        gate, capture, settings, people=PeopleBindingConfig(roster), **extra
    )
    actor = Actor("worker", "s", kind)
    scope = ExecutionScope(ArtifactRef("a", "d"), actor, "req-1", 10**9, "l")
    return caps.context(scope), gate, capture, roster


async def test_a_batch_actor_learns_who_is_admitted_and_the_audit_does_not_say():
    context, _, capture, _ = build()
    assert await context.person("alex") == ALEX
    assert await context.person("mallory") is None
    assert capture.frames == [(FRAME, "started", False), (FRAME, "ok", False)] * 2


async def test_a_roster_that_cannot_answer_is_unavailable_never_absent():
    context, _, capture, roster = build()
    roster.down = True
    with pytest.raises(PeopleError) as refused:
        await context.person("alex")
    assert (refused.value.code, str(refused.value)) == ("unavailable", "unavailable")
    assert capture.frames[-1] == (FRAME, "unavailable", False)


@pytest.mark.parametrize(
    ("raised", "seen"),
    [("not_known", "not_known"), ("unavailable", "unavailable"), ("x", "unavailable")],
)
async def test_only_a_lasting_lack_of_an_answer_keeps_its_own_code(raised, seen):
    context, _, capture, roster = build()

    async def person(subject):
        raise PeopleError(raised, subject)

    roster.person = person
    with pytest.raises(PeopleError) as refused:
        await context.person("alex")
    assert (refused.value.code, refused.value.detail) == (seen, "")
    assert capture.frames[-1] == (FRAME, seen, False)


@pytest.mark.parametrize("kind", ["person", "service"])
async def test_only_a_batch_actor_may_ask(kind: str):
    context, _, capture, roster = build(kind=kind)
    with pytest.raises(PeopleError, match="permission_denied"):
        await context.person("alex")
    assert roster.asked == []
    assert capture.frames == [(FRAME, "permission_denied", False)]


async def test_an_undeclared_use_and_a_closed_scope_are_refused():
    context, _, capture, roster = build(settings={})
    with pytest.raises(PeopleError, match="not_declared"):
        await context.person("alex")
    assert capture.frames == [(FRAME, "not_declared", False)]
    context, gate, _, _ = build()
    gate.live = False
    with pytest.raises(PeopleError, match="permission_denied"):
        await context.person("alex")
    assert roster.asked == []


async def test_a_subject_must_be_a_name():
    context, _, capture, roster = build()
    for bad in ("", "x" * 513, cast(str, None)):
        with pytest.raises(PeopleError, match="invalid_request"):
            await context.person(bad)
    assert capture.frames[:2] == [
        (FRAME, "started", False),
        (FRAME, "invalid_request", False),
    ]
    assert len(capture.frames) == 6 and roster.asked == []


async def test_who_asks_is_checked_before_what_is_asked():
    for code, given in (
        ("permission_denied", {"kind": "person"}),
        ("not_declared", {"settings": {}}),
    ):
        context, _, capture, _ = build(**given)
        with pytest.raises(PeopleError, match=code):
            await context.person("")
        assert capture.frames == [(FRAME, code, False)]


def test_a_declaration_needs_a_roster_and_the_exact_shape():
    with pytest.raises(PeopleError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    for bad in (None, {}, [], {"operations": []}, {"operations": ["read", "write"]}):
        with pytest.raises(PeopleError, match="invalid_request"):
            build(settings={"people": bad})


async def test_the_ledger_decides_at_admission_and_at_each_call():
    store = MemoryStore()
    ledger = Ledger(store, Policy(), lambda: datetime.now(UTC))
    (draft,) = permission_drafts(SETTINGS)
    assert (draft.key, draft.risk, draft.required) == (
        "people/read/roster",
        "data",
        True,
    )
    (request,) = await ledger.submit(
        "app", "r1", "a" * 64, (draft,), requested_by="author"
    )

    async def permissions() -> PermissionBindingConfig:
        return PermissionBindingConfig(
            ledger, "app", "r1", await ledger.grants("app", "r1")
        )

    with pytest.raises(PermissionsError, match="permission_pending"):
        build(permissions=await permissions())
    await ledger.decide(request.id, "approve", OPS, decision_id="d", expected_version=1)
    context, _, _, roster = build(permissions=await permissions())
    assert await context.person("alex") == ALEX
    await ledger.revoke(ledger._state.granted[request.id], "no longer needed", OPS)
    with pytest.raises(PeopleError, match="permission_denied"):
        await context.person("alex")
    assert roster.asked == ["alex"]


@pytest.mark.parametrize("roles", ["member", [1], None])
def test_a_local_entry_with_malformed_roles_is_refused(roles: object):
    people = {"alex": {"profile": {}, "operations": [], "roles": roles}}
    with pytest.raises(ValueError, match="list of names"):
        LocalIdentities(people, max_sessions=1, ttl_seconds=1)


def test_a_local_entry_names_only_declared_roles():
    people = {"alex": {"profile": {}, "operations": [], "roles": ["admin"]}}
    with pytest.raises(
        ValueError, match="people: admin; name them in LocalApplication.roles"
    ):
        LocalIdentities(people, max_sessions=1, ttl_seconds=1, roles=["member"])
    LocalIdentities(people, max_sessions=1, ttl_seconds=1, roles=["member", "admin"])


def test_the_published_schema_takes_what_the_host_takes():
    path = (
        Path(__file__).parents[2] / "docs/helix/02-design/schemas/identity.schema.json"
    )
    schema = json.loads(path.read_text())
    assert schema["required"] == list(schema["properties"]) == ["operations"]
    assert not schema["additionalProperties"]
    assert parse_people({"operations": schema["properties"]["operations"]["const"]})
