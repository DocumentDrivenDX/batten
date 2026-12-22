"""People admitted by invitation on a Databricks App (SD-034, slice 5a).

What a deployment needs before the operator may allow invitations, and who a signed-in person
is on Databricks for the shared door (`batten.hosting.invited`). An invited person is
identified by the headers the Apps proxy forwards, as a roster person is, and never by their
own workspace token (SD-034 5.8)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from batten.capabilities import Caller, InvitationsBindingConfig
from batten.capabilities.compose import LateGate
from batten.contracts import Actor, Observations
from batten.hosting.invited import (
    ADMITTED,
    ATTEMPTS,
    AUDIT_UNAVAILABLE,
    JOIN_UNAVAILABLE,
    LIMITED,
    NOT_INVITED,
    UNAVAILABLE,
    UNKNOWN,
    Guests,
    InvitationsPlan,
    InvitedDoor,
    LateHost,
    Runner,
    Served,
    invitations_config,
    joined_operations,
)
from batten.hosting.invited import caller_of as shared_caller
from batten.invitations import (
    Person,
    Store,
    check_release,
    parse_allowance,
    parse_declaration,
)
from batten.postgres import StoreFamily
from batten.postgres.invitations import PostgresInvitations

from ._documents import user_id
from ._release import Release
from ._stores_binding import StoresPlan

_LOG = logging.getLogger("batten.hosting.databricks")


def forwarded(actor: Actor) -> Person:
    """Who a forwarded person is: the subject, the workspace user id and the address."""
    session = actor.session or ""
    return Person(actor.subject, user_id(session), actor.subject.removeprefix("user:"))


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


class InvitedPeople(InvitedDoor):
    """The shared door, for people the Apps proxy forwards."""

    def __init__(
        self,
        store: Store,
        log: Observations,
        window: float,
        clock: Callable[[], float],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        super().__init__(store, log, window, clock, now, forwarded, _LOG)


async def _nobody(actor: Actor) -> Caller | None:
    return None


def invitations_binding(
    plan: InvitationsPlan | None,
    application: str,
    family: StoreFamily | None,
    gate: LateGate,
    served: Served | None,
) -> InvitationsBindingConfig | None:
    """`context.invitations()` on a Databricks App or job: the store in the stores schema, the
    host's entitlements through `gate` once it is bound, and the caller where people are
    `served`. A job host has no caller, so it may revoke, list and remove but not create."""
    if plan is None:
        return None
    store: Store | None = None
    if plan.allowance is not None:
        if family is None:
            raise ValueError("invitations need the stores binding")
        store = PostgresInvitations(family.source, application)
    caller = _nobody if served is None else served.caller
    return invitations_config(plan, store, gate, caller)


class Doors(Protocol):
    """The doors of a Databricks App: the roster, the people a group admitted, and the
    invited door where the operator allows invitations, with each person's groups."""

    @property
    def people(self) -> Mapping[str, object]: ...

    @property
    def guests(self) -> Guests: ...

    @property
    def invited(self) -> InvitedDoor | None: ...

    def groups(self, actor: Actor) -> frozenset[str] | None: ...


def entitled_as(doors: Doors) -> Callable[[Actor], str]:
    """The subject a person's entitlement rows name (SD-034 5.4): the permanent id of somebody
    only an invitation admits, the id `joined` was given, else their sign-in subject."""

    def person(actor: Actor) -> str:
        door = doors.invited
        if door is None or not door.only(doors, actor.subject):
            return actor.subject
        held = door.held.entry(actor.subject)
        if held is None:
            raise RuntimeError("the person's admission is not known")
        return str(held["key"])

    return person


def caller_of(
    people: Mapping[str, Mapping[str, Any]],
) -> Callable[[Actor], Awaitable[Caller | None]]:
    """Who a person actor is for `context.invitations()`, on Databricks."""
    return shared_caller(people, forwarded)


__all__ = [
    "ADMITTED",
    "ATTEMPTS",
    "AUDIT_UNAVAILABLE",
    "JOIN_UNAVAILABLE",
    "LIMITED",
    "NOT_INVITED",
    "UNAVAILABLE",
    "UNKNOWN",
    "InvitationsPlan",
    "InvitedPeople",
    "LateHost",
    "Runner",
    "Served",
    "Doors",
    "caller_of",
    "entitled_as",
    "forwarded",
    "invitations_binding",
    "invitations_plan",
    "joined_operations",
]
