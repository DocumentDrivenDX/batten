"""The door that admits people by invitation, on any host that keeps them (SD-034 5.2 and 5.6).

The host gives it the store, the audit record and who a signed-in actor is on its platform
(`who`); the door reads their admissions, joins them by a link, and runs the release's
`joined` operation for each admission it has not run in this process."""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Protocol
from urllib.parse import quote

from batten.contracts import Actor, Observations, OperationOutcome, outcome_of
from batten.invitations import (
    Admission,
    InvitationError,
    Join,
    Joined,
    Person,
    Store,
    parse_token,
    secret_matches,
)

from ._held import Guest, Guests

ADMITTED = "identity:admitted"
NOT_INVITED = "not_invited"
UNAVAILABLE = "admitted_unavailable"
JOIN_UNAVAILABLE = "join_unavailable"
AUDIT_UNAVAILABLE = "audit_unavailable"
UNKNOWN = "invitation_unknown"
LIMITED = "join_limited"
ATTEMPTS = 5
"""How many joins one person may try in a window once `check` has let them through."""

Who = Callable[[Actor], Person]
"""Who a signed-in actor is on the host's platform: subject, platform user id and address."""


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


Runner = Callable[[Admission], Awaitable[OperationOutcome]]


class _Others(Protocol):
    """The other doors: the roster, and the people a group admitted."""

    @property
    def people(self) -> Mapping[str, object]: ...

    @property
    def guests(self) -> Guests: ...


class InvitedDoor:
    """The people an invitation admitted, each read from the store at most once a `window`.

    A read that fails refuses that person only (`admitted_unavailable`), and one that finds no
    live admission refuses them (`not_invited`). The roles are those of every live admission,
    and the key is the permanent id they share. A person removed from their last admission is
    refused at their first call after the next read. `who` says who a signed-in actor is on
    the host's platform; `logger` is where a `joined` run that does not succeed is said."""

    def __init__(
        self,
        store: Store,
        log: Observations,
        window: float,
        clock: Callable[[], float],
        now: Callable[[], datetime],
        who: Who,
        logger: logging.Logger,
    ) -> None:
        self._who, self._logger = who, logger
        self.held = Guests(window, clock)
        self._store, self._log, self._window = store, log, window
        self._clock, self._now = clock, now
        self._ran: set[tuple[str, str]] = set()
        self._attempts: dict[str, tuple[float, int]] = {}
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
        session, person = actor.session or "", self._who(actor)
        try:
            found = await self._store.admissions(person.user_id)
        except Exception:
            return UNAVAILABLE
        live = [a for a in found if a.removed_at is None]
        if not live:
            self.held.end(actor)
            return NOT_INVITED
        email = person.email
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
                outcome = await runner(admission)
            except Exception as error:
                self._logger.warning(
                    "invitations: joined failed: %s", type(error).__name__
                )
                continue
            if outcome.status == "succeeded":
                self._ran.add(done)
            else:
                self._logger.warning(
                    "invitations: joined ended %s (%s); tried again at the next read",
                    outcome.status,
                    outcome.code or "-",
                )

    async def check(self, actor: Actor, token: object, fields: object) -> str | None:
        """Why a join is refused before anything about it is recorded, or None: a token or
        fields not well formed, an id no invitation has or a wrong secret (all
        `invitation_unknown`), a store that cannot be read (`join_unavailable`), or more than
        `ATTEMPTS` joins by one person in a window (`join_limited`). The gate records these
        as it records its own refusals, so a stranger cannot fill the record."""
        if (
            not isinstance(token, str)
            or not isinstance(fields, Mapping)
            or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in fields.items()
            )
        ):
            return UNKNOWN
        try:
            id, secret = parse_token(token)
            found = await self._store.get(id)
        except InvitationError:
            return UNKNOWN
        except Exception:
            return JOIN_UNAVAILABLE
        if found is None or not secret_matches(found, secret):
            return UNKNOWN
        return self._attempt(actor.subject)

    def _attempt(self, subject: str) -> str | None:
        now = self._clock()
        if len(self._attempts) >= 1024:
            self._attempts = {
                s: t for s, t in self._attempts.items() if t[0] + self._window > now
            }
        since, count = self._attempts.get(subject, (now, 0))
        if since + self._window <= now:
            since, count = now, 0
        self._attempts[subject] = (since, count + 1)
        return LIMITED if count >= ATTEMPTS else None

    async def join(
        self,
        actor: Actor,
        token: str,
        fields: Mapping[str, str],
        on_roster: bool,
    ) -> str | None:
        """Admit the signed-in person by a link `check` let through, under the required audit
        row `identity:admitted`, or say why not. Nothing is done when the start of the record
        cannot be written, and the admission is not kept when its end cannot be: the store
        writes that row within the join (SD-034 5.2)."""
        record = _Record(self._log, actor, f"invitation={parse_token(token)[0]}")
        person = self._who(actor)
        unwritten: list[BaseException] = []

        async def closing(joined: Joined) -> None:
            try:
                await record.observe(ADMITTED, _joined(joined), True)
            except Exception as error:
                unwritten.append(error)
                raise

        try:
            await record.observe(ADMITTED, "started", True)
        except Exception:
            return AUDIT_UNAVAILABLE
        try:
            await self._store.join(
                Join(token, person, self._now(), dict(fields), on_roster, closing)
            )
        except Exception as error:
            if unwritten:
                return AUDIT_UNAVAILABLE
            code = (
                error.code if isinstance(error, InvitationError) else JOIN_UNAVAILABLE
            )
            with contextlib.suppress(Exception):
                await record.observe(ADMITTED, outcome_of(error), True)
            return code
        self.held.end(actor)
        return None
