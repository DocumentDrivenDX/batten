"""Admission by group: a person on no roster is let in while the workspace says they are in a
group the operator marked with `admit`. What it needs to start, and what it keeps."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Any, Protocol

from batten.asgi import IngressDenials
from batten.contracts import (
    WORKSPACE_PERSON,
    Actor,
    AuditFacts,
    Observations,
    audit_facts,
    audited,
)
from batten.hosting.invited import Guest
from batten.hosting.invited import Guests as Guests

from ._documents import GROUP_KEY, user_id
from ._stores_binding import StoresPlan

ADMITTED = "identity:admitted"
FIRST_ADMISSION = "identity:first_admission"
NO_PERMANENT_ID = "no_permanent_id"
NO_GROUP = "no_admitting_group"
NOT_ADDED = "not_added"  # in an admitting group, with no role in the installed tables
PIN_UNAVAILABLE = "pin_unavailable"
AUDIT_UNAVAILABLE = "audit_unavailable"


def check_admission(stores: StoresPlan | None, served: bool) -> None:
    """Refuse to start where a group would admit people the host could not serve or pin.
    `served`: a prepared worker, or UMF tables, where a group admits only the people the
    operator added (SD-033)."""
    if not served:
        raise ValueError(
            "a group can admit people only to a deployment with a prepared worker or UMF tables"
        )
    if stores is None or not {"audit", "identity"} <= set(stores.components):
        # The row `identity:admitted` is the only record of why somebody in no approved
        # document got in, so it must outlive the App's own disk.
        raise ValueError(
            "admission by group needs the stores binding to list audit and identity"
        )


def refuse_reused_logins(
    roster: Mapping[str, Mapping[str, Any]], added: Mapping[str, str]
) -> None:
    """A roster login the operator added under another workspace user id would act as the
    role of the person it was added for, and read their rows: the login has passed to
    somebody else. The start is refused, on every path, until the operator settles it
    (SD-033). The text names nobody."""
    reused = sum(
        1
        for subject, entry in roster.items()
        if subject in added and user_id(str(entry["id"])) != added[subject]
    )
    if reused:
        raise ValueError(
            f"{reused} roster login(s) were added to the tables under another workspace "
            "user id; the roster gives them to somebody else, who would read the first "
            "person's rows. Correct the roster, or see SD-033 section 7"
        )


class Pins(Protocol):
    """Whose each login is, shared by every instance (`batten.postgres.identity`)."""

    async def admit(self, subject: str, user_id: str) -> bool: ...


def guest(actor: Actor, roles: frozenset[str], until: float) -> Guest:
    """The entry a roster would have had for `actor`, with the roles of their groups."""
    email, session = actor.subject.removeprefix("user:"), actor.session or ""
    return Guest(
        session,
        {
            "id": session,
            "key": GROUP_KEY + user_id(session),
            "email": email,
            "name": email,
            "roles": sorted(roles),
        },
        until,
    )


class Seen(Protocol):
    """Whom a shared installation has admitted (`batten.postgres.identity`)."""

    async def first(
        self, subject: str, path: str, recorded: Callable[[], Awaitable[None]]
    ) -> bool: ...


class Doors(Protocol):
    """The doors of a host's gate: its roster, whom a group admitted, and invitations."""

    @property
    def people(self) -> Mapping[str, Mapping[str, Any]]: ...
    @property
    def guests(self) -> Guests: ...
    @property
    def invited(self) -> Any: ...


def permanent(doors: Doors, actor: Actor) -> tuple[str, str] | None:
    """An admitted person's permanent id, and the door that admitted them: the workspace user
    id of a roster or group person, the minted id of an invited one (SD-035 3.3)."""
    entry = doors.people.get(actor.subject)
    if entry is not None:
        found = user_id(str(entry["id"]))
        return (WORKSPACE_PERSON + found, "roster") if found.isdigit() else None
    guest = doors.guests.entry(actor.subject)
    if guest is not None:
        return str(guest["key"]), "group"
    held = None if doors.invited is None else doors.invited.held.entry(actor.subject)
    return None if held is None else (str(held["key"]), "invitation")


class FirstAdmissions:
    """The first admission of each person on a shared table installation (SD-035 3.4): the
    row and its audit record, in one transaction, before the person's first call goes on. A
    failed write refuses the call. Who is known already is kept in memory as well."""

    def __init__(self, seen: Seen, log: Observations, limit: int = 4096) -> None:
        self._seen, self._log, self._limit = seen, log, limit
        self._known: set[str] = set()

    async def enter(self, doors: Doors, actor: Actor) -> str | None:
        """None once the admitted person's first admission is recorded, else the reason."""
        found = permanent(doors, actor)
        if found is None:
            return NO_PERMANENT_ID
        return await self.admit(actor, *found)

    async def admit(self, actor: Actor, subject: str, path: str) -> str | None:
        """None once `subject` (a permanent id) has been recorded, else the reason."""
        if subject in self._known:
            return None
        facts = audit_facts() or AuditFacts()
        named = {**facts.attributes, "subject": subject, "path": path}

        async def recorded() -> None:
            with audited(replace(facts, attributes=named)):
                await self._log.capture(
                    actor, FIRST_ADMISSION, uuid.uuid4().hex, "admitted", False
                )

        try:
            await self._seen.first(subject, path, recorded)
        except Exception:
            return AUDIT_UNAVAILABLE
        if len(self._known) >= self._limit:
            self._known.clear()
        self._known.add(subject)
        return None


class Door:
    """What admitting somebody needs once the host runs: the pins, and the audit record."""

    def __init__(self, pins: Pins, log: Observations) -> None:
        self._pins, self._log, self._denials = pins, log, IngressDenials(log)

    async def admit(self, actor: Actor, groups: frozenset[str]) -> str | None:
        """Pin the login and record the admission, or say why not. `groups` are the admitting
        ones the person is in; the record has their ids and never a name."""
        try:
            ours = await self._pins.admit(actor.subject, user_id(actor.session or ""))
        except Exception:
            return PIN_UNAVAILABLE
        if not ours:
            return "mismatch"
        facts = audit_facts() or AuditFacts()
        named = {**facts.attributes, "groups": ",".join(sorted(groups))}
        try:
            with audited(replace(facts, attributes=named)):
                await self._log.capture(
                    actor, ADMITTED, uuid.uuid4().hex, "admitted", False
                )
        except Exception:
            return AUDIT_UNAVAILABLE
        return None

    async def refused(self, actor: Actor, reason: str) -> None:
        """Somebody who was admitted no longer is: the reason, for the audit record only."""
        await self._denials.refuse(reason, actor)
