"""Admission by group: a person on no roster is let in while the workspace says they are in a
group the operator marked with `admit`. What it needs to start, and what it keeps."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

from batten.asgi import IngressDenials
from batten.contracts import Actor, AuditFacts, Observations, audit_facts, audited

from ._documents import GROUP_KEY, user_id
from ._stores_binding import StoresPlan

ADMITTED = "identity:admitted"
NO_GROUP = "no_admitting_group"
NOT_ADDED = "not_added"  # in an admitting group, with no role in the installed tables
PIN_UNAVAILABLE = "pin_unavailable"
AUDIT_UNAVAILABLE = "audit_unavailable"


def check_admission(
    settings: Mapping[str, object], stores: StoresPlan | None, served: bool
) -> None:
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
    for name in ("agents", "realtime"):
        # Their turns and streams outlive a request, and do not yet ask again.
        if name in settings:
            raise ValueError(
                f"a group cannot admit people to a release that declares {name}"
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


@dataclass(frozen=True)
class Guest:
    """Somebody a group admitted, as the workspace last described them. They are admitted until
    `until`. Their entry is kept for one more window, so that a call which was just allowed
    still finds it."""

    session: str
    entry: Mapping[str, Any]
    until: float

    def ended(self, now: float) -> Guest:
        return replace(self, until=min(self.until, now))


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


class Guests:
    """The people a group admitted, by subject. The worker reads from a thread of its own, so
    nothing here iterates over what the host may be changing."""

    def __init__(self, window: float, clock: Callable[[], float]) -> None:
        self._held: dict[str, Guest] = {}
        self._window, self._clock = window, clock

    def admitted(self, actor: Actor) -> bool:
        held = self._held.get(actor.subject)
        return (
            held is not None
            and held.session == actor.session
            and held.until > self._clock()
        )

    def entry(self, subject: str) -> dict[str, Any] | None:
        """The entry of somebody admitted now or up to one window ago."""
        held = self._held.get(subject)
        if held is None or held.until + self._window <= self._clock():
            return None
        return dict(held.entry)

    def subjects(self) -> list[str]:
        return [s for s in list(self._held) if self.entry(s) is not None]

    def keep(self, subject: str, held: Guest) -> None:
        self._held[subject] = held

    def end(self, actor: Actor) -> None:
        held = self._held.get(actor.subject)
        if held is not None and held.session == actor.session:
            self._held[actor.subject] = held.ended(self._clock())

    def prune(self) -> None:
        for subject in list(self._held):
            if self.entry(subject) is None:
                self._held.pop(subject, None)

    def clear(self) -> None:
        self._held.clear()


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
