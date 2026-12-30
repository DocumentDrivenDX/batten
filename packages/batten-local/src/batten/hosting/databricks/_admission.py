from __future__ import annotations

import hmac
import uuid
from collections.abc import Mapping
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
from batten.hosting.invited import AUDIT_UNAVAILABLE, Guest
from batten.hosting.invited import FirstAdmissions as FirstAdmissions
from batten.hosting.invited import Guests as Guests
from batten.hosting.invited import Seen as Seen
from batten.hosting.sources import SignedIn

from ._documents import GROUP_KEY, user_id
from ._stores_binding import StoresPlan

ADMITTED = "identity:admitted"
NO_PERMANENT_ID = "no_permanent_id"
NO_GROUP = "no_admitting_group"
NOT_ADDED = "not_added"
PIN_UNAVAILABLE = "pin_unavailable"


def check_admission(stores: StoresPlan | None, served: bool) -> None:
    if not served:
        raise ValueError(
            "a group can admit people only to a deployment with a prepared application or UMF tables"
        )
    if stores is None or not {"audit", "identity"} <= set(stores.components):
        raise ValueError(
            "admission by group needs the stores binding to list audit and identity"
        )


def refuse_reused_logins(
    roster: Mapping[str, Mapping[str, Any]], added: Mapping[str, str]
) -> None:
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
    async def admit(self, subject: str, user_id: str) -> bool: ...


def guest(actor: Actor, roles: frozenset[str], until: float) -> Guest:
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


class Doors(Protocol):
    @property
    def people(self) -> Mapping[str, Mapping[str, Any]]: ...
    @property
    def guests(self) -> Guests: ...
    @property
    def invited(self) -> Any: ...


def permanent(doors: Doors, actor: Actor) -> tuple[str, str] | None:
    entry = doors.people.get(actor.subject)
    if entry is not None:
        found = user_id(str(entry["id"]))
        return (WORKSPACE_PERSON + found, "roster") if found.isdigit() else None
    guest = doors.guests.entry(actor.subject)
    if guest is not None:
        return str(guest["key"]), "group"
    held = None if doors.invited is None else doors.invited.held.entry(actor.subject)
    return None if held is None else (str(held["key"]), "invitation")


async def enter(first: FirstAdmissions, doors: Doors, actor: Actor) -> str | None:
    found = permanent(doors, actor)
    if found is None:
        return NO_PERMANENT_ID
    return await first.admit(actor, *found)


class Door:
    def __init__(self, pins: Pins, log: Observations) -> None:
        self._pins, self._log, self._denials = pins, log, IngressDenials(log)

    async def admit(self, actor: Actor, groups: frozenset[str]) -> str | None:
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
        await self._denials.refuse(reason, actor)


def rostered(
    people: Mapping[str, Mapping[str, object]], found: SignedIn
) -> Actor | str:
    if found.email is None:
        return "unknown"
    user = f"user:{found.email}"
    entry = people.get(user)
    if entry is None:
        return "unknown"
    if not hmac.compare_digest(found.subject.encode(), str(entry["id"]).encode()):
        return "mismatch"
    return Actor(user, session=found.session)
