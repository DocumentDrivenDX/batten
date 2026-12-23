"""`context.invitations()`: who may invite, within which limits, and what the audit says."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from batten.capabilities import (
    Caller,
    HostCapabilities,
    InvitationsBindingConfig,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.entitlements import Decision
from batten.invitations import (
    Allowance,
    InvitationError,
    Join,
    Person,
    Scope,
    parse_token,
)
from batten.invitations.memory import MemoryStore
from batten.permissions import Approver, Ledger, PermissionsError, Policy
from batten.permissions import MemoryStore as LedgerStore

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
ROOM = Scope("room", "room-1")
OTHER = Scope("room", "room-2")
HOST = Person("user:host@example.test", "1001", "host@example.test")
ANA = Person("user:ana@example.test", "2001", "ana@example.test")
WEEK = timedelta(days=7)
SETTINGS: dict[str, object] = {
    "invitations": {
        "invitable": {
            "guest": {"inviters": ["organizer"], "scopes": ["room"]},
            "member": {
                "inviters": ["organizer"],
                "scopes": ["room"],
                "sharedLink": True,
            },
        },
        "joinFields": {"guest": ["title"]},
        "joined": "grant_invited",
    }
}
OPS = Approver("ops", frozenset({"operator"}))
ALLOWANCE = Allowance(timedelta(days=30), 50)


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames: list[tuple[str, str, bool]] = []
        self.down = False

    async def capture(self, actor, operation, invocation, status, mutation):
        if self.down:
            raise OSError("audit store is down")
        self.frames.append((operation, status, mutation))


class Entitled:
    """`host` may invite to room-1 only; the asked questions are kept."""

    def __init__(self):
        self.asked: list[tuple[str, str, str, str]] = []
        self.reason = "not_entitled"

    async def decide(self, actor, action, kind, id, *, scope=None):
        self.asked.append((actor.subject, action, kind, id))
        if actor.kind == "batch":
            return Decision(True, "allowed")
        allowed = actor.subject == HOST.subject and (kind, id) == ("room", "room-1")
        return Decision(allowed, "allowed" if allowed else self.reason)


class World:
    def __init__(self, allowance: Allowance | None):
        self.store, self.entitled = MemoryStore(), Entitled()
        self.roles: dict[str, frozenset[str]] = {HOST.subject: frozenset({"organizer"})}
        self.binding = InvitationsBindingConfig(
            self.store, self.entitled, self.caller, allowance, lambda: NOW
        )

    async def caller(self, actor: Actor) -> Caller | None:
        roles = self.roles.get(actor.subject)
        person = HOST if actor.subject == HOST.subject else None
        return None if roles is None or person is None else Caller(person, roles)


def build(
    settings: dict[str, object] = SETTINGS,
    subject: str = HOST.subject,
    kind: Any = "person",
    allowance: Allowance | None = ALLOWANCE,
    delegation: str | None = None,
    **extra: Any,
):
    gate, capture, world = Gate(), Capture(), World(allowance)
    caps = HostCapabilities(gate, capture, settings, invitations=world.binding, **extra)
    actor = Actor(subject, "s", kind, delegation)
    scope = ExecutionScope(ArtifactRef("a", "d"), actor, "req-1", 10**9, "l")
    return caps.context(scope).invitations(), gate, capture, world


CREATE = "role=guest scope=room:room-1"


async def test_an_entitled_organizer_invites_and_the_audit_names_what_and_where():
    invitations, _, capture, world = build()
    made = await invitations.create(
        "guest", ROOM, lifetime=WEEK, email="ana@example.test"
    )
    assert made.invitation.inviter == HOST
    assert made.invitation.expires_at == NOW + WEEK
    assert made.invitation.email == "ana@example.test"
    kept = await world.store.get(made.invitation.id)
    assert kept is not None and kept.inviter == HOST and kept.role == "guest"
    assert parse_token(made.token)[0] == made.invitation.id
    assert world.entitled.asked == [(HOST.subject, "invite", "room", "room-1")]
    assert capture.frames == [
        ("invitations:create", f"started {CREATE}", True),
        ("invitations:create", f"ok invitation={made.invitation.id} {CREATE}", True),
    ]
    said = " ".join(status for _, status, _ in capture.frames)
    assert "ana" not in said and made.token.split(".")[1] not in said


async def test_the_application_never_sees_the_secret_hash():
    invitations, *_ = build()
    made = await invitations.create("member", ROOM, lifetime=WEEK, uses=2)
    seen = [made.invitation, *await invitations.list(ROOM)]
    seen.append(await invitations.revoke(made.invitation.id))
    assert all(not hasattr(view, "secret_hash") for view in seen)
    assert {view.id for view in seen} == {made.invitation.id}


async def test_a_value_the_caller_gives_cannot_forge_an_audit_field():
    invitations, _, capture, _ = build()
    with pytest.raises(InvitationError, match="invalid_request"):
        await invitations.list(Scope("room", "r-1 count=9\nx"))
    assert capture.frames[0] == (
        "invitations:list",
        "started scope=room:r-1%20count%3D9%0Ax",
        False,
    )


async def test_the_link_admits_the_invited_person_through_the_store():
    invitations, *_, world = build()
    made = await invitations.create(
        "guest", ROOM, lifetime=WEEK, email="ana@example.test"
    )
    joined = await world.store.join(Join(made.token, ANA, NOW, {"title": "Counsel"}))
    assert (joined.new, joined.admission.role, joined.admission.scope) == (
        True,
        "guest",
        ROOM,
    )


async def test_a_shared_link_needs_a_role_that_allows_one():
    invitations, *_ = build()
    shared = await invitations.create("member", ROOM, lifetime=WEEK, uses=20)
    assert shared.invitation.email is None and shared.invitation.limit == 20
    with pytest.raises(InvitationError, match="not_shareable"):
        await invitations.create("guest", ROOM, lifetime=WEEK, uses=20)


@pytest.mark.parametrize(
    ("role", "scope", "lifetime", "uses", "code"),
    [
        ("owner", ROOM, WEEK, 1, "not_invitable"),
        ("member", Scope("desk", "d-1"), WEEK, 2, "not_entitled"),
        ("member", ROOM, timedelta(days=31), 2, "lifetime_not_allowed"),
        ("member", ROOM, WEEK, 51, "uses_not_allowed"),
        ("member", OTHER, WEEK, 2, "not_entitled"),
    ],
)
async def test_the_release_rules_the_ceilings_and_the_entitlement_each_refuse(
    role, scope, lifetime, uses, code
):
    invitations, _, capture, world = build()
    with pytest.raises(InvitationError) as refused:
        await invitations.create(role, scope, lifetime=lifetime, uses=uses)
    assert refused.value.code == code
    where = f"role={role} scope={scope.kind}:{scope.id}"
    assert capture.frames[-1] == ("invitations:create", f"{code} {where}", True)
    assert await world.store.listed(scope) == ()


async def test_an_entitlement_that_cannot_be_decided_refuses():
    invitations, *_, world = build()
    world.entitled.reason = "entitlement_unavailable"
    with pytest.raises(InvitationError, match="entitlement_unavailable"):
        await invitations.create("member", OTHER, lifetime=WEEK, uses=2)


async def test_a_caller_whose_roles_cannot_invite_is_refused():
    invitations, *_, world = build()
    world.roles[HOST.subject] = frozenset({"guest"})
    with pytest.raises(InvitationError, match="not_inviter"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)


@pytest.mark.parametrize("kind", ["batch", "service"])
async def test_only_a_person_creates(kind: str):
    invitations, _, capture, world = build(kind=kind)
    with pytest.raises(InvitationError, match="permission_denied"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)
    assert world.entitled.asked == []
    assert capture.frames[-1] == (
        "invitations:create",
        "permission_denied role=member scope=room:room-1",
        True,
    )


async def test_nobody_acting_for_the_person_creates():
    invitations, *_, world = build(delegation="agent:helper")
    with pytest.raises(InvitationError, match="permission_denied"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)
    assert world.entitled.asked == []
    assert await world.store.listed(ROOM) == ()


async def test_a_person_the_host_cannot_name_is_refused():
    invitations, *_, world = build(subject="user:nobody@example.test")
    with pytest.raises(InvitationError, match="permission_denied"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)
    assert world.entitled.asked == []


async def test_a_caller_answer_for_somebody_else_is_refused():
    invitations, *_, world = build()

    async def other(actor):
        return Caller(ANA, frozenset({"organizer"}))

    object.__setattr__(world.binding, "caller", other)
    with pytest.raises(InvitationError, match="permission_denied"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)


@pytest.mark.parametrize(
    "call",
    [
        {"role": "member", "scope": ("room", "room-1")},
        {"role": "member", "scope": Scope("", "room-1")},
        {"role": "member", "scope": Scope("room", "x" * 513)},
        {"role": "member", "scope": Scope("room", "a\nb")},
        {"role": 3},
        {"lifetime": 7},
        {"uses": "2"},
        {"uses": True},
        {"email": b"ana@example.test", "uses": 1},
    ],
)
async def test_arguments_out_of_shape_are_invalid_requests(call: dict[str, Any]):
    invitations, *_, world = build()
    given: dict[str, Any] = {
        "role": "member",
        "scope": ROOM,
        "lifetime": WEEK,
        "uses": 2,
        **call,
    }
    with pytest.raises(InvitationError, match="invalid_request"):
        await invitations.create(**given)
    assert world.entitled.asked == []


async def test_revoke_list_and_remove_need_the_entitlement_and_are_audited():
    invitations, _, capture, world = build()
    made = await invitations.create(
        "guest", ROOM, lifetime=WEEK, email="ana@example.test"
    )
    first = made.invitation.id
    joined = await world.store.join(Join(made.token, ANA, NOW, {"title": "Counsel"}))
    assert await invitations.list(ROOM) == (made.invitation,)
    revoked = await invitations.revoke(first)
    assert revoked.revoked_at == NOW
    person = joined.admission.person_id
    assert await invitations.remove(person, ROOM) == 1
    assert await invitations.remove(person, ROOM) == 0
    gone = f"person={person.replace(':', '%3A')} scope=room:room-1"
    assert capture.frames[2:] == [
        ("invitations:list", "started scope=room:room-1", False),
        ("invitations:list", "ok count=1 scope=room:room-1", False),
        ("invitations:revoke", f"started invitation={first}", True),
        ("invitations:revoke", f"ok role=guest {CREATE[11:]} invitation={first}", True),
        ("identity:removed", f"started {gone}", True),
        ("identity:removed", f"ok removed=1 {gone}", True),
        ("identity:removed", f"started {gone}", True),
        ("identity:removed", f"ok removed=0 {gone}", True),
    ]
    for call in (
        invitations.list(OTHER),
        invitations.remove(joined.admission.person_id, OTHER),
    ):
        with pytest.raises(InvitationError, match="not_entitled"):
            await call


async def test_a_person_not_entitled_to_the_scope_cannot_revoke():
    invitations, *_, world = build()
    made = await invitations.create("member", ROOM, lifetime=WEEK, uses=2)
    host_store = world.store
    other, _, other_capture, other_world = build(subject=ANA.subject)
    object.__setattr__(other_world.binding, "store", host_store)
    with pytest.raises(InvitationError, match="invitation_unknown"):
        await other.revoke(made.invitation.id)
    assert other_capture.frames[-1][1].startswith("not_entitled ")
    kept = await host_store.get(made.invitation.id)
    assert kept is not None and kept.revoked_at is None
    other_world.entitled.reason = "entitlement_unavailable"
    with pytest.raises(InvitationError, match="entitlement_unavailable"):
        await other.revoke(made.invitation.id)


async def test_a_batch_actor_may_revoke_list_and_remove_but_not_create():
    invitations, *_ = build(subject="app", kind="batch")
    assert await invitations.list(ROOM) == ()
    assert await invitations.remove("invited:" + "0" * 32, ROOM) == 0
    with pytest.raises(InvitationError, match="invitation_unknown"):
        await invitations.revoke("0" * 32)


async def test_invitations_left_off_by_the_operator_refuse_every_call():
    invitations, _, capture, world = build(allowance=None)
    for call in (
        invitations.create("member", ROOM, lifetime=WEEK, uses=2),
        invitations.list(ROOM),
        invitations.revoke("0" * 32),
        invitations.remove("invited:" + "0" * 32, ROOM),
    ):
        with pytest.raises(InvitationError, match="not_enabled"):
            await call
    assert world.entitled.asked == []
    assert [status.split()[0] for _, status, _ in capture.frames] == ["not_enabled"] * 4


async def test_an_undeclared_use_is_refused():
    invitations, _, capture, _ = build(settings={})
    with pytest.raises(InvitationError, match="not_declared"):
        await invitations.list(ROOM)
    assert capture.frames == [
        ("invitations:list", "not_declared scope=room:room-1", False)
    ]


async def test_a_closed_scope_is_refused_before_anything_is_read():
    invitations, gate, _, world = build()
    gate.live = False
    with pytest.raises(InvitationError, match="permission_denied"):
        await invitations.list(ROOM)
    assert world.entitled.asked == []


async def test_nothing_is_created_when_the_start_cannot_be_recorded():
    invitations, _, capture, world = build()
    capture.down = True
    with pytest.raises(InvitationError, match="audit_unavailable"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)
    assert world.entitled.asked == []
    assert await world.store.listed(ROOM) == ()


async def test_a_creation_whose_end_cannot_be_recorded_is_uncertain():
    invitations, _, capture, world = build()
    original = capture.capture

    async def once(actor, operation, invocation, status, mutation):
        if not status.startswith("started"):
            raise OSError("audit store is down")
        await original(actor, operation, invocation, status, mutation)

    capture.capture = once
    with pytest.raises(InvitationError, match="uncertain"):
        await invitations.create("member", ROOM, lifetime=WEEK, uses=2)


def test_a_declaration_needs_a_host_that_keeps_invitations():
    with pytest.raises(InvitationError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), SETTINGS)
    with pytest.raises(ValueError, match="invalid_declaration"):
        build(settings={"invitations": {"joined": "x"}})


async def test_the_ledger_decides_at_admission_and_at_each_call():
    ledger = Ledger(LedgerStore(), Policy(), lambda: datetime.now(UTC))
    (draft,) = permission_drafts(SETTINGS)
    assert (draft.key, draft.risk, draft.required) == (
        "invitations/admit/people",
        "external",
        True,
    )
    assert draft.params == {
        "roles": {
            "guest": {
                "inviters": ["organizer"],
                "scopes": ["room"],
                "sharedLink": False,
                "joinFields": ["title"],
            },
            "member": {
                "inviters": ["organizer"],
                "scopes": ["room"],
                "sharedLink": True,
                "joinFields": [],
            },
        },
        "joined": "grant_invited",
    }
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
    invitations, *_ = build(permissions=await permissions())
    assert await invitations.list(ROOM) == ()
    await ledger.revoke(ledger._state.granted[request.id], "no longer needed", OPS)
    with pytest.raises(InvitationError, match="permission_denied"):
        await invitations.list(ROOM)
