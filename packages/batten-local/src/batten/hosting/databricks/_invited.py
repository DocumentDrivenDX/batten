"""People admitted by invitation on a Databricks App (SD-034, slice 5a).

What a deployment needs before the operator may allow invitations, the door that admits an
invited person from the host's store, joining by a link, and the run of the release's `joined`
operation as the batch actor. An invited person is identified by the headers the Apps proxy
forwards, as a roster person is, and never by their own workspace token (SD-034 5.8)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from urllib.parse import quote

from batten.capabilities import Caller, InvitationsBindingConfig
from batten.capabilities.compose import LateGate
from batten.contracts import (
    Actor,
    ExecutionScope,
    Observations,
    OperationCall,
    outcome_of,
    recorded,
)
from batten.entitlements import Decision
from batten.invitations import (
    Admission,
    Allowance,
    Declaration,
    Invitation,
    InvitationError,
    Join,
    Joined,
    Person,
    Scope,
    Store,
    check_release,
    parse_allowance,
    parse_declaration,
    parse_token,
)
from batten.postgres import StoreFamily
from batten.postgres.invitations import PostgresInvitations
from batten.runtime import Host

from ._admission import Guest, Guests
from ._documents import user_id
from ._release import Release
from ._stores_binding import StoresPlan

ADMITTED = "identity:admitted"
NOT_INVITED = "not_invited"
UNAVAILABLE = "admitted_unavailable"
JOIN_UNAVAILABLE = "join_unavailable"
_KEYS = uuid.UUID("6f1b52c4-3c55-4f0b-9a35-2a3f7c1d9e10")
_LOG = logging.getLogger("batten.hosting.databricks")


@dataclass(frozen=True)
class InvitationsPlan:
    """The release's declaration, and the operator's ceilings: None when the operator left
    invitations off, so every call of `context.invitations()` is refused and nobody joins."""

    declaration: Declaration
    allowance: Allowance | None


def invitations_plan(
    settings: Mapping[str, object],
    access: Mapping[str, Any],
    release: Release,
    stores: StoresPlan | None,
    tables: bool,
    jobs: bool,
) -> InvitationsPlan | None:
    """Refuse to start where the release's declaration does not match the release, or where the
    operator allows invitations on a deployment that could not keep, record or serve them."""
    allowance = (
        parse_allowance(access["invitations"]) if "invitations" in access else None
    )
    if "invitations" not in settings:
        if "invitations" in access:
            raise ValueError("access.invitations needs a release that declares them")
        return None
    declaration = parse_declaration(settings["invitations"])
    entitled = release.entitlements
    if entitled is None:
        raise ValueError("invitations need the release to declare entitlements")
    check_release(
        declaration,
        roles=release.roles,
        operations={operation.id: operation for operation in release.operations},
        kinds=entitled.kinds,
        actions=entitled.actions,
    )
    if allowance is None:
        return InvitationsPlan(declaration, None)
    if tables:
        raise ValueError(
            "invitations are refused with UMF tables until the shared database role "
            "with a signed person is built (SD-034 5.9)"
        )
    if stores is None or not {"audit", "identity"} <= set(stores.components):
        raise ValueError(
            "invitations need the stores binding to list audit and identity"
        )
    if not jobs:
        raise ValueError("invitations need the jobs service principal to run `joined`")
    if release.jobs is not None and declaration.joined not in release.jobs:
        raise ValueError("the `joined` operation needs `job: true` in the release")
    return InvitationsPlan(declaration, allowance)


def _field(value: str) -> str:
    return quote(value, safe="")


class _Record:
    """The audit of one join: every row names the invitation the link carries."""

    def __init__(self, log: Observations, actor: Actor, about: str) -> None:
        self._log, self._actor, self._about = log, actor, about
        self._invocation = uuid.uuid4().hex

    async def check(self, operation: str) -> None:
        return None

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        await self._log.capture(
            self._actor,
            operation,
            self._invocation,
            f"{outcome} {self._about}",
            mutation,
        )


def _joined(found: Joined) -> str:
    admission = found.admission
    scope = f"{_field(admission.scope.kind)}:{_field(admission.scope.id)}"
    return (
        f"ok person={admission.person_id} role={_field(admission.role)} "
        f"scope={scope} new={str(found.new).lower()}"
    )


Runner = Callable[[Admission], Awaitable[bool]]


class _Others(Protocol):
    """The other doors: the roster, and the people a group admitted."""

    @property
    def people(self) -> Mapping[str, object]: ...

    @property
    def guests(self) -> Guests: ...


class InvitedPeople:
    """The people an invitation admitted, each read from the store at most once a `window`.

    A read that fails refuses that person only (`admitted_unavailable`), and one that finds no
    live admission refuses them (`not_invited`). The roles are those of every live admission,
    and the key is the permanent id they share. A person removed from their last admission is
    refused at their first call after the next read."""

    def __init__(
        self,
        store: Store,
        log: Observations,
        window: float,
        clock: Callable[[], float],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.held = Guests(window, clock)
        self._store, self._log, self._window = store, log, window
        self._clock, self._now = clock, now
        self._ran: set[tuple[str, str]] = set()
        self.runner: Runner | None = None

    def admitted(self, actor: Actor) -> bool:
        return self.held.admitted(actor)

    def only(self, others: _Others, subject: str) -> bool:
        """Whether only this door admits `subject`, and not the roster or a group."""
        return (
            subject not in others.people
            and others.guests.entry(subject) is None
            and self.held.entry(subject) is not None
        )

    async def admit(self, actor: Actor) -> str | None:
        """None when a live admission lets the person in, else the reason for the record."""
        if self.held.admitted(actor):
            return None
        session = actor.session or ""
        try:
            found = await self._store.admissions(user_id(session))
        except Exception:
            return UNAVAILABLE
        live = [a for a in found if a.removed_at is None]
        if not live:
            self.held.end(actor)
            return NOT_INVITED
        email = actor.subject.removeprefix("user:")
        entry = {
            "id": session,
            "key": live[0].person_id,
            "email": email,
            "name": email,
            "roles": sorted({a.role for a in live}),
        }
        self.held.prune()
        self.held.keep(
            actor.subject, Guest(session, entry, self._clock() + self._window)
        )
        await self._run(live)
        return None

    async def _run(self, live: list[Admission]) -> None:
        """Run `joined` once in this process for each admission. One that fails is tried
        again at the person's next read; the run's key makes a second run replay the first."""
        runner = self.runner
        if runner is None:
            return
        for admission in live:
            done = (admission.invitation_id, admission.user_id)
            if done in self._ran:
                continue
            try:
                succeeded = await runner(admission)
            except Exception as error:
                _LOG.warning("invitations: joined failed: %s", type(error).__name__)
                succeeded = False
            if succeeded:
                self._ran.add(done)

    async def join(
        self,
        actor: Actor,
        token: object,
        fields: object,
        on_roster: bool,
    ) -> str | None:
        """Admit the signed-in person by the link token, under the required audit row
        `identity:admitted`, or say why not. Nothing is recorded when its start cannot be."""
        try:
            about = (
                f"invitation={parse_token(token)[0]}" if isinstance(token, str) else ""
            )
        except InvitationError:
            about = ""
        record = _Record(self._log, actor, about or "invitation=-")
        session = actor.session or ""
        email = actor.subject.removeprefix("user:")
        person = Person(actor.subject, user_id(session), email)
        given = fields if isinstance(fields, Mapping) else None

        async def call() -> Joined:
            if (
                not isinstance(token, str)
                or given is None
                or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in given.items()
                )
            ):
                raise InvitationError("invitation_unknown")
            return await self._store.join(
                Join(token, person, self._now(), dict(given), on_roster)
            )

        seen: list[Joined] = []

        async def run() -> Joined:
            seen.append(await call())
            return seen[0]

        def outcome(error: BaseException | None) -> str:
            return outcome_of(error) if error or not seen else _joined(seen[0])

        try:
            await recorded(
                record,
                ADMITTED,
                True,
                run,
                lambda code, _: InvitationError(code),
                outcome,
            )
        except InvitationError as error:
            return error.code
        except Exception:
            return JOIN_UNAVAILABLE
        self.held.end(actor)
        return None


class LateHost(LateGate):
    """The late gate that also answers for the host's entitlements and runs `joined`, for code
    built before the host is. Until `bind` every decision is `entitlement_unavailable` and
    nothing runs."""

    def __init__(self) -> None:
        super().__init__()
        self._found: Host | None = None

    def bind(self, host: object) -> None:
        super().bind(cast(Host, host))
        self._found = host if isinstance(host, Host) else None

    async def decide(
        self,
        actor: Actor,
        action: str,
        kind: str,
        id: str,
        *,
        scope: ExecutionScope | None = None,
    ) -> Decision:
        found = None if self._found is None else self._found.entitlements
        if found is None:
            return Decision(False, "entitlement_unavailable")
        return await found.decide(actor, action, kind, id, scope=scope)

    def runner(self, operation: str, actor: Actor, seconds: float) -> Runner:
        """Run `operation` as `actor` for one admission: the permanent id, the role, the
        scope and the given fields, keyed by the invitation and the user id."""

        async def run(admission: Admission) -> bool:
            host = self._found
            if host is None:
                return False
            text = f"{admission.invitation_id}:{admission.user_id}"
            key = uuid.uuid5(_KEYS, text).hex
            scope = await host.open_scope(
                actor,
                key,
                deadline_monotonic=host.services.monotonic() + seconds,
                operation=operation,
            )
            inputs = {
                "person": admission.person_id,
                "role": admission.role,
                "scope_kind": admission.scope.kind,
                "scope_id": admission.scope.id,
                "fields": dict(admission.fields),
            }
            issued = admission.joined_at.astimezone(UTC)
            try:
                outcome = await host.invoke(
                    OperationCall(
                        operation,
                        inputs,
                        actor,
                        key,
                        scope=scope,
                        issued_at=issued.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                    )
                )
            finally:
                await host.close_scope(scope)
            return outcome.status == "succeeded"

        return run


def caller_of(
    people: Mapping[str, Mapping[str, Any]],
) -> Callable[[Actor], Awaitable[Caller | None]]:
    """Who a person actor is for `context.invitations()`: their entry as the gate admitted it,
    roster, group or invitation alike, with the roles it gives them."""

    async def caller(actor: Actor) -> Caller | None:
        entry = people.get(actor.subject)
        if entry is None or actor.session is None or entry["id"] != actor.session:
            return None
        person = Person(actor.subject, user_id(actor.session), str(entry["email"]))
        return Caller(person, frozenset(entry["roles"]))

    return caller


class _Off:
    """The store of a release whose operator left invitations off. Every call of the
    capability is refused `not_enabled` before it reaches a store."""

    async def add(self, invitation: Invitation) -> None:
        raise InvitationError("not_enabled")

    async def get(self, id: str) -> Invitation | None:
        raise InvitationError("not_enabled")

    async def listed(self, scope: Scope) -> tuple[Invitation, ...]:
        raise InvitationError("not_enabled")

    async def join(self, join: Join) -> Joined:
        raise InvitationError("not_enabled")

    async def revoke(self, id: str, at: datetime) -> Invitation:
        raise InvitationError("not_enabled")

    async def admissions(self, user_id: str) -> tuple[Admission, ...]:
        raise InvitationError("not_enabled")

    async def remove(self, person_id: str, scope: Scope, at: datetime) -> int:
        raise InvitationError("not_enabled")


@dataclass(frozen=True)
class Served:
    """What a host that serves people knows of them: who a person actor is for
    `context.invitations()`, and the entry of a person an invitation admitted, for
    `context.person()`."""

    caller: Callable[[Actor], Awaitable[Caller | None]]
    invited: Callable[[str], Mapping[str, Any] | None]


async def _nobody(actor: Actor) -> Caller | None:
    return None


def invitations_binding(
    plan: InvitationsPlan | None,
    application: str,
    family: StoreFamily | None,
    gate: LateGate,
    served: Served | None,
) -> InvitationsBindingConfig | None:
    """`context.invitations()` on a Databricks host: the store in the stores schema, the
    host's entitlements through `gate` once it is bound, and the caller where people are
    `served`. A job host has no caller, so it may revoke, list and remove but not create."""
    if plan is None:
        return None
    entitled = gate if isinstance(gate, LateHost) else LateHost()
    store: Store = _Off()
    if plan.allowance is not None:
        if family is None:
            raise ValueError("invitations need the stores binding")
        store = PostgresInvitations(family.source, application)
    caller = _nobody if served is None else served.caller
    return InvitationsBindingConfig(store, entitled, caller, plan.allowance)
