"""The Databricks provider of `batten.identity/1`.

Two faces, one `check`:

- a signed-in person, resolved from the headers Databricks Apps forwards
  (`x-forwarded-email`, `x-forwarded-user`) against the deployment's roster, and allowed an
  operation only when one of their roles is among the roles the application declares for it;
- the environment's service principal, as a batch actor, for the declared job functions only.
  It never arrives over HTTP.

The person's forwarded access token is held for the one request that carries it, in a
`TokenVault`, and `ForwardedCredentials` hands it to a declared use for that person's own call and
nobody else's. Nothing here is durable. `Actor.delegation` is not used for the token: the
generated UMF providers refuse an actor that carries one."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, cast

from batten.contracts import Actor
from batten.hosting.local.artifacts import may_call
from starlette.requests import Request

from ._admission import (
    NO_GROUP,
    NOT_ADDED,
    PIN_UNAVAILABLE,
    Door,
    Guests,
    guest,
    refuse_reused_logins,
)
from ._credentials import CEILING_SECONDS, ForwardedCredentials, TokenVault
from ._deployment import IDENTITY, Deployment, JobsPlan
from ._documents import identity_form, user_id, workspaces
from ._forwarded import MAX_TOKEN_BYTES, ForwardedPeople, clean
from ._group_names import EffectivePeople, GroupNames, worker_groups
from ._invited import UNAVAILABLE, InvitedPeople, joined_operations
from ._workspace_me import TokenVerifier, Verified, WorkspaceMe

INTERFACE = {"id": "batten.identity", "version": "1"}
TOKEN_HEADER = "x-forwarded-access-token"
SNAPSHOT = "snapshot"
UNVERIFIED = "unverified"
RETRY_SECONDS = 10.0
"""How long a failed second read for a roster person is left alone. They keep their own roles."""
NOT_BY_GROUP = frozenset({NO_GROUP, NOT_ADDED, UNVERIFIED})
"""Why a group did not admit somebody whom an invitation may still admit."""


class JobIdentity:
    """Admits the service principal, as a batch actor, for the plan's functions only, and for
    the release's `joined` operation where invitations are allowed (SD-034 5.2). It
    needs the roles a person would: a function whose action names roles the principal does not
    hold, or declares no authorization, is refused before a hook runs. A principal that may
    not call an allowed `joined` refuses the start: no invited person would be let in."""

    def __init__(self, deployment: Deployment, plan: JobsPlan) -> None:
        self._entry = deployment.identities[plan.run_as]
        joined = joined_operations(deployment.invitations)
        self._subject, self._functions = plan.run_as, plan.functions | joined
        roles = cast(list[str], self._entry["roles"])
        self._granted = frozenset(
            f for f in self._functions if may_call(deployment.grants, f, roles)
        )
        if not joined <= self._granted:
            raise ValueError("the jobs service principal may not call `joined`")

    def actor(self) -> Actor:
        return Actor(self._subject, session=self._entry["id"], kind="batch")

    async def check(self, actor: Actor, operation: str) -> bool:
        return (
            actor == self.actor()
            and operation in self._functions
            and operation in self._granted
        )


@dataclass(frozen=True)
class _Read:
    """One answer of the workspace about a token, worth `verification_ttl` seconds."""

    user: str
    name: str
    until: float
    groups: Mapping[str, str] | None


class DatabricksPersonIdentities:
    """Bind verified Apps proxy people to a roster and declared operation grants.

    With `admitting`, a person on no roster is admitted while the workspace says they are in one
    of those groups, for one read at a time, once `open_door` has given the pins and the record.
    With `inviting`, a person on no roster whom no group admits is admitted while they hold a
    live admission by invitation, once the host has set `invited` (SD-034)."""

    provider = IDENTITY

    def __init__(
        self,
        people: dict[str, dict[str, object]],
        grants: Mapping[str, frozenset[str] | None],
        verifier: TokenVerifier | None = None,
        *,
        verification_ttl: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        group_roles: Mapping[str, frozenset[str]] | None = None,
        admitting: frozenset[str] = frozenset(),
        token_ceiling: float = CEILING_SECONDS,
        group_names: GroupNames = None,
        inviting: bool = False,
    ) -> None:
        if (group_roles or admitting) and verifier is None:
            raise ValueError("group roles need token verification")
        if group_names is not None and verifier is None:
            raise ValueError("group names need token verification")
        self.group_names = group_names
        self.people = people
        self._group_roles = group_roles or {}
        if not admitting <= set(self._group_roles):
            raise ValueError("an admitting group needs roles")
        self._admitting = admitting
        self._roster_ids = {user_id(str(p["id"])) for p in people.values()}
        self._workspaces = workspaces(people.values())
        self._groups: dict[str, tuple[Mapping[str, str], float]] = {}
        self.guests = Guests(verification_ttl, clock)
        self._door: Door | None = None
        self._inviting, self.invited = inviting, cast(InvitedPeople | None, None)
        self._grants = grants
        self._forwarded = ForwardedPeople(self.people)
        self.vault = TokenVault(token_ceiling, clock)
        self.credentials = ForwardedCredentials(self.vault)
        self._verifier, self._ttl, self._clock = verifier, verification_ttl, clock
        self._verified: dict[str, _Read] = {}
        self._admitted: dict[tuple[str, Actor], _Read] = {}
        self._asking: dict[tuple[str, Actor], asyncio.Task[str | None]] = {}
        self._retry: dict[str, float] = {}
        self._added: Mapping[str, str] | None = None

    def admit_added(self, added: Mapping[str, str]) -> None:
        """The people the operator added to the installed tables, read at start. Before this,
        with UMF tables, a group admits nobody. See `refuse_reused_logins`."""
        refuse_reused_logins(self.people, added)
        self._added = dict(added)

    @property
    def verifies_tokens(self) -> bool:
        return self._verifier is not None

    def open_door(self, door: Door | None) -> None:
        """Let groups admit people, or with None stop: nobody is admitted by a group before the
        host has its stores and its record, or after it closed them."""
        self._door = door
        if door is None:
            self.guests.clear()
            self._admitted.clear()

    def identify(self, request: Request) -> Actor | str:
        """The person the headers name, or the reason class for refusing. Where a group or an
        invitation admits, the actor may be on no roster: nobody is admitted until `refusal`
        has said so."""
        found = self._forwarded.identify(request)
        if found != "unknown" or not (self._admitting or self._inviting):
            return found
        subject = f"user:{request.headers['x-forwarded-email']}"
        session = request.headers["x-forwarded-user"]
        if not identity_form(subject, session):
            return "malformed"
        if user_id(session) in self._roster_ids:
            return "mismatch"
        if self._workspaces and session.split("@", 1)[1] not in self._workspaces:
            return "mismatch"
        return Actor(subject, session=session)

    def resolve(self, request: Request) -> Actor | None:
        """The roster person the headers name; never somebody a group may admit."""
        return self._forwarded.resolve(request)

    async def check(self, actor: Actor, operation: str) -> bool:
        """With `groupNames`, a person whose groups could not be read is refused."""
        if not await self.still_admitted(actor) or (
            self.group_names is not None and self.groups(actor) is None
        ):
            return False
        return self._granted(self.effective_people[actor.subject], operation)

    async def still_admitted(self, actor: Actor) -> bool:
        """Whether this host admits the person now. When the last read of their groups is too
        old it is made again, with the token the request or the turn still holds. Without an
        answer a roster person keeps their roster roles, and anybody else is refused."""
        if (
            actor.kind != "person"
            or not actor.subject.startswith("user:")
            or actor.session is None
        ):
            return False
        entry = self.people.get(actor.subject)
        if entry is not None:
            if not hmac.compare_digest(
                actor.session.encode(), str(entry["id"]).encode()
            ):
                return False
            await self._refresh(actor)
            return True
        invited = self.invited
        if self.guests.admitted(actor) or (
            invited is not None and invited.admitted(actor)
        ):
            return True
        if self._door is None and invited is None:
            return False
        reason = await self.refusal(actor, self.vault.token_for(actor))
        if reason is not None and self._door is not None:
            await self._door.refused(actor, reason)
        return reason is None

    async def _refresh(self, actor: Actor) -> None:
        """Read a roster person's groups again when a group may grant them a role, or the
        worker sees them."""
        subject, now = actor.subject, self._clock()
        held = self._groups.get(subject)
        if (
            (not self._group_roles and self.group_names is None)
            or (held is not None and held[1] > now)
            or self._retry.get(subject, now) > now
        ):
            return
        token = self.vault.token_for(actor)
        if token is not None and await self.refusal(actor, token) is not None:
            now = self._clock()
            if len(self._retry) >= 1024:
                self._retry = {s: at for s, at in self._retry.items() if at > now}
            self._retry[subject] = now + RETRY_SECONDS

    @property
    def effective_people(self) -> Mapping[str, dict[str, Any]]:
        """The roster with each person's effective roles (roster plus group-granted), and the
        people a group or an invitation admitted, for the hosted worker's identity input, receipts and
        `/session`. It admits nobody: an admitted person stays in it one window longer."""
        return EffectivePeople(self)

    def effective(self, subject: str, entry: Mapping[str, Any]) -> dict[str, Any]:
        """A roster person's roles plus the roles their groups grant, as last read from the
        workspace. Groups older than the verification window, or never read, grant nothing.
        With `groupNames`, also what the worker sees of their groups (`_group_names`)."""
        held, found = self._groups.get(subject), dict(entry)
        roster, now = subject in self.people, self._clock()
        if roster and self._group_roles and held is not None and held[1] > now:
            roles = {*cast(list[str], entry["roles"]), *self._roles_of(held[0])}
            found["roles"] = sorted(roles)
        if self.group_names is not None:
            groups = worker_groups(self.group_names, self._held(subject) or {})
            found["attributes"] = {"groups": groups}
        return found

    def _roles_of(self, groups: Iterable[str]) -> frozenset[str]:
        return frozenset().union(*(self._group_roles.get(g, ()) for g in groups))

    def groups(self, actor: Actor) -> frozenset[str] | None:
        """The person's workspace group ids as last read, for entitlements (CONTRACT-035).
        None when they were never read or are too old. They outlive the verification by one
        more window, so a call admitted at its end is still decided; a new request re-reads
        them first."""
        held, invited = self._held(actor.subject), self.invited
        if held is None and invited is not None and invited.only(self, actor.subject):
            return frozenset()
        return None if held is None else frozenset(held)

    def _held(self, subject: str) -> Mapping[str, str] | None:
        """`groups`, with each group's display name as the workspace last gave it."""
        held = self._groups.get(subject)
        if held is None or held[1] + self._ttl <= self._clock():
            return None
        return held[0]

    def _granted(self, entry: Mapping[str, object], operation: str) -> bool:
        """Roles the application declares for an operation narrow it, and a declared policy is
        left to the worker's own check. An operation that declares neither is refused."""
        return may_call(self._grants, operation, cast(list[str], entry["roles"]))

    async def verified(self, actor: Actor, token: str | None) -> bool:
        """Whether `refusal` has no reason to refuse."""
        return await self.refusal(actor, token) is None

    async def refusal(
        self, actor: Actor, token: str | None, *, invited: bool = True
    ) -> str | None:
        """None when the person is admitted, else the reason class for the audit record. The
        doors are asked in order: the roster, the admitting groups, then invitations. An
        invited person is admitted by the forwarded headers and their live admissions; their
        token is not asked about (SD-034 5.4 and 5.8). Without `invited` the last door is not
        asked, and `no_admitting_group` means a fresh read found them in no admitting group."""
        if actor.subject in self.people or not self._inviting:
            return await self._verify(actor, token)
        reason: str | None = NO_GROUP
        if self._admitting and self._verifier is not None:
            reason = await self._verify(actor, token)
            if reason not in NOT_BY_GROUP:
                return reason
        if not invited:
            return reason
        if self.invited is None:
            return UNAVAILABLE
        return await self.invited.admit(actor)

    async def _verify(self, actor: Actor, token: str | None) -> str | None:
        """None when the person is admitted, else the reason class for the audit record. With a
        verifier the token must belong to the forwarded person. Without one, None.

        A forged header cannot also bring a token the workspace attributes to that person.
        The result is cached by the token's hash, never the token. The person's groups ride
        in the same cache entry, so they are re-read when the verification is, and a person
        removed from a group loses its roles, or their admission by it, within
        `verification_ttl`. Requests that meet an old entry together share one read."""
        if self._verifier is None:
            return None
        if token is None:
            return UNVERIFIED
        key = hashlib.sha256(token.encode()).hexdigest(), actor
        read = self._verified.get(key[0])
        if (
            read is not None
            and read.until > self._clock()
            and (actor.subject in self.people or self._admitted.get(key) is read)
        ):
            return self._settle(actor, read, self._fits(actor, read))
        asking = self._asking.get(key)
        if asking is None:
            asking = asyncio.create_task(self._ask(key, token, self._verifier))
            self._asking[key] = asking
            asking.add_done_callback(lambda _: self._asking.pop(key, None))
        return await asyncio.shield(asking)

    async def _ask(
        self, key: tuple[str, Actor], token: str, verifier: TokenVerifier
    ) -> str | None:
        hashed, actor = key
        now = self._clock()
        read = self._verified.get(hashed)
        if read is None or read.until <= now:
            found = await verifier(token)
            if found is None:
                self._verified.pop(hashed, None)
                self._drop(actor)
                return UNVERIFIED
            if len(self._verified) >= 1024:
                self._verified.clear()
            groups = found[2] if len(found) > 2 else None
            if groups is not None and not isinstance(groups, Mapping):
                groups = dict.fromkeys(groups, "")
            read = _Read(found[0], found[1], now + self._ttl, groups)
            self._verified[hashed] = read
        reason = self._fits(actor, read)
        if reason is None and actor.subject not in self.people:
            reason = await self._enter(key, read)
        return self._settle(actor, read, reason)

    def _fits(self, actor: Actor, read: _Read) -> str | None:
        """Whether the answer is about this person and, off the roster, lets them in."""
        entry = self.people.get(actor.subject)
        email = actor.subject.removeprefix("user:") if entry is None else entry["email"]
        session = actor.session if entry is None else entry["id"]
        if not hmac.compare_digest(
            read.name.encode(), str(email).encode()
        ) or read.user != user_id(str(session)):
            return UNVERIFIED
        if entry is None:
            if read.groups is None:
                return UNVERIFIED
            if self._admitting.isdisjoint(read.groups):
                return NO_GROUP
            if self._added is not None and actor.subject not in self._added:
                return NOT_ADDED
            if self._added is not None and self._added[actor.subject] != read.user:
                return "mismatch"
        return None

    async def _enter(self, key: tuple[str, Actor], read: _Read) -> str | None:
        """Admit somebody by their groups, once for each read: the pin, then the record."""
        if self._door is None:
            return PIN_UNAVAILABLE
        reason = await self._door.admit(
            key[1], self._admitting.intersection(read.groups or ())
        )
        if reason is None:
            now = self._clock()
            self._admitted = {k: r for k, r in self._admitted.items() if r.until > now}
            self.guests.prune()
            self._admitted[key] = read
        return reason

    def _settle(self, actor: Actor, read: _Read, reason: str | None) -> str | None:
        """Use what the answer says about this person, or nothing the workspace said before."""
        if reason is not None:
            self._drop(actor)
            return reason
        if read.groups is None:
            self._groups.pop(actor.subject, None)
            return None
        if len(self._groups) >= 1024:
            now = self._clock()
            self._groups = {
                s: g for s, g in self._groups.items() if g[1] + self._ttl > now
            }
        self._groups[actor.subject] = (read.groups, read.until)
        if actor.subject not in self.people:
            roles = self._roles_of(read.groups)
            self.guests.keep(actor.subject, guest(actor, roles, read.until))
        return None

    def _drop(self, actor: Actor) -> None:
        self._groups.pop(actor.subject, None)
        self.guests.end(actor)

    @contextmanager
    def bind(self, actor: Actor, request: Request) -> Generator[None]:
        """Hold this request's token for `actor` until the request ends."""
        tokens = request.headers.getlist(TOKEN_HEADER)
        with self.vault.hold(actor, tokens[0] if len(tokens) == 1 else None):
            yield

    @staticmethod
    def token_of(request: Request) -> str | None:
        tokens = request.headers.getlist(TOKEN_HEADER)
        if len(tokens) == 1 and clean(tokens[0], MAX_TOKEN_BYTES):
            return tokens[0]
        return None


class DatabricksIdentities(DatabricksPersonIdentities):
    """The deployed Apps roster, including its optional job service principal."""

    def __init__(
        self,
        deployment: Deployment,
        verifier: TokenVerifier | None = None,
        *,
        verification_ttl: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        token_ceiling: float = CEILING_SECONDS,
    ) -> None:
        super().__init__(
            deployment.identities,
            deployment.grants,
            verifier,
            verification_ttl=verification_ttl,
            clock=clock,
            group_roles=deployment.group_roles,
            admitting=deployment.admitting,
            token_ceiling=token_ceiling,
            group_names=deployment.group_names,
            inviting=deployment.invitations is not None
            and deployment.invitations.allowance is not None,
        )
        self._worker = deployment.command is not None
        if deployment.data.tables:
            self._added = {}
        self._jobs = (
            None
            if deployment.jobs is None
            else JobIdentity(deployment, deployment.jobs)
        )

    def batch_actor(self) -> Actor:
        """The service principal as a batch actor; the deployment must declare jobs."""
        if self._jobs is None:
            raise ValueError("deployment declares no jobs")
        return self._jobs.actor()

    async def check(self, actor: Actor, operation: str) -> bool:
        if actor.kind == "batch":
            return self._jobs is not None and await self._jobs.check(actor, operation)
        return await super().check(actor, operation)

    def _granted(self, entry: Mapping[str, object], operation: str) -> bool:
        return (self._worker and operation == SNAPSHOT) or super()._granted(
            entry, operation
        )


__all__ = [
    "DatabricksIdentities",
    "DatabricksPersonIdentities",
    "EffectivePeople",
    "ForwardedPeople",
    "JobIdentity",
    "TokenVault",
    "TokenVerifier",
    "Verified",
    "ForwardedCredentials",
    "WorkspaceMe",
]
