from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from batten.contracts import Actor
from batten.hosting.local.artifacts import may_call
from batten.hosting.sources import SignedIn
from starlette.requests import Request

from ._admission import (
    NO_GROUP,
    NOT_ADDED,
    PIN_UNAVAILABLE,
    Door,
    FirstAdmissions,
    Guests,
    enter,
    guest,
    permanent,
    refuse_reused_logins,
    rostered,
)
from ._credentials import CEILING_SECONDS, ForwardedCredentials, TokenVault
from ._deployment import IDENTITY, Deployment
from ._documents import identity_form, user_id, workspaces
from ._group_names import EffectivePeople, GroupNames, worker_groups
from ._invited import UNAVAILABLE, InvitedPeople
from ._job_identity import JobIdentity
from ._platforms import Platform
from ._workspace_me import TokenVerifier, Verified, WorkspaceMe

INTERFACE = {"id": "batten.identity", "version": "1"}
SNAPSHOT = "snapshot"
UNVERIFIED = "unverified"
RETRY_SECONDS = 10.0
"""How long a failed second read for a roster person is left alone. They keep their own roles."""
NOT_BY_GROUP = frozenset({NO_GROUP, NOT_ADDED, UNVERIFIED})
"""Why a group did not admit somebody whom an invitation may still admit."""


@dataclass(frozen=True)
class _Read:
    user: str
    name: str
    until: float
    groups: Mapping[str, str] | None


class DatabricksPersonIdentities:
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
        platform: Platform,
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
        self.first_admissions: FirstAdmissions | None = None
        self._inviting, self.invited = inviting, cast(InvitedPeople | None, None)
        self._grants = grants
        self.platform, self.source = platform, platform.source()
        self.vault = TokenVault(token_ceiling, clock)
        self.credentials = ForwardedCredentials(self.vault)
        self._verifier, self._ttl, self._clock = verifier, verification_ttl, clock
        self._verified: dict[str, _Read] = {}
        self._admitted: dict[tuple[str, Actor], _Read] = {}
        self._asking: dict[tuple[str, Actor], asyncio.Task[str | None]] = {}
        self._retry: dict[str, float] = {}
        self._added: Mapping[str, str] | None = None

    def admit_added(self, added: Mapping[str, str]) -> None:
        refuse_reused_logins(self.people, added)
        self._added = dict(added)

    @property
    def verifies_tokens(self) -> bool:
        return self._verifier is not None

    def open_door(self, door: Door | None) -> None:
        self._door = door
        if door is None:
            self.guests.clear()
            self._admitted.clear()

    async def identify(self, request: Request) -> Actor | str:
        found = await self.source.identify(request)
        return found if isinstance(found, str) else self.actor_of(found)

    async def resolve(self, request: Request) -> Actor | None:
        found = await self.source.identify(request)
        actor = rostered(self.people, found) if isinstance(found, SignedIn) else None
        return actor if isinstance(actor, Actor) else None

    def actor_of(self, found: SignedIn) -> Actor | str:
        actor = rostered(self.people, found)
        if actor != "unknown" or not (self._admitting or self._inviting):
            return actor
        if found.email is None:
            return "malformed"
        subject, session = f"user:{found.email}", found.session
        if not identity_form(subject, session):
            return "malformed"
        if user_id(session) in self._roster_ids:
            return "mismatch"
        if self._workspaces and session.split("@", 1)[1] not in self._workspaces:
            return "mismatch"
        return Actor(subject, session=session)

    async def check(self, actor: Actor, operation: str) -> bool:
        if not await self.still_admitted(actor) or (
            self.group_names is not None and self.groups(actor) is None
        ):
            return False
        return self._granted(self.effective_people[actor.subject], operation)

    async def still_admitted(self, actor: Actor) -> bool:
        if (
            actor.kind != "person"
            or not actor.subject.startswith("user:")
            or actor.session is None
            or not await self.source.still_signed_in(actor.session)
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
        return EffectivePeople(self)

    def effective(self, subject: str, entry: Mapping[str, Any]) -> dict[str, Any]:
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
        held, invited = self._held(actor.subject), self.invited
        if held is None and invited is not None and invited.only(self, actor.subject):
            return frozenset()
        return None if held is None else frozenset(held)

    def _held(self, subject: str) -> Mapping[str, str] | None:
        held = self._groups.get(subject)
        if held is None or held[1] + self._ttl <= self._clock():
            return None
        return held[0]

    def _granted(self, entry: Mapping[str, object], operation: str) -> bool:
        return may_call(self._grants, operation, cast(list[str], entry["roles"]))

    def permanent_id(self, actor: Actor) -> str | None:
        found = permanent(self, actor)
        return None if found is None else found[0]

    async def refusal(
        self, actor: Actor, token: str | None, *, invited: bool = True
    ) -> str | None:
        reason = await self._admission(actor, token, invited)
        if reason is None and self.first_admissions is not None:
            reason = await enter(self.first_admissions, self, actor)
        return reason

    async def _admission(
        self, actor: Actor, token: str | None, invited: bool
    ) -> str | None:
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


class DatabricksIdentities(DatabricksPersonIdentities):
    def __init__(
        self,
        deployment: Deployment,
        verifier: TokenVerifier | None = None,
        *,
        verification_ttl: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        token_ceiling: float = CEILING_SECONDS,
        platform: Platform,
    ) -> None:
        if deployment.platform != platform.name:
            raise ValueError("the deployment was prepared for another host platform")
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
            platform=platform,
        )
        self._worker = deployment.command is not None
        if deployment.data.per_person:
            self._added = {}
        self._jobs = (
            None
            if deployment.jobs is None
            else JobIdentity(deployment, deployment.jobs)
        )
        self._companions = {c.principal: c.operations for c in deployment.companions}
        self._started: dict[str, str] = {}

    def companion_actor(self, companion: str) -> Actor:
        """The actor of a bound companion (SD-023) for a new start: a service actor whose
        session is the start's id. A new start replaces the last one's."""
        subject = f"companion:{companion}"
        if subject not in self._companions:
            raise ValueError(f"companion {companion} is not bound")
        self._started[subject] = secrets.token_hex(16)
        return Actor(subject, session=self._started[subject], kind="service")

    def batch_actor(self) -> Actor:
        if self._jobs is None:
            raise ValueError("deployment declares no jobs")
        return self._jobs.actor()

    async def still_admitted(self, actor: Actor) -> bool:
        """A bound companion keeps its place until revoked or replaced by a new start."""
        if actor.kind == "service":
            started = self._started.get(actor.subject)
            return (
                actor.subject in self._companions
                and actor.subject in self.people
                and started is not None
                and actor.session is not None
                and hmac.compare_digest(actor.session.encode(), started.encode())
            )
        return await super().still_admitted(actor)





    async def check(self, actor: Actor, operation: str) -> bool:
        if actor.kind == "batch":
            return self._jobs is not None and await self._jobs.check(actor, operation)
        if actor.kind == "service":
            return self._companion_may(actor, operation)
        return await super().check(actor, operation)

    def _companion_may(self, actor: Actor, operation: str) -> bool:
        """This start's companion, an operation its release lists, and roles that pass."""
        listed = self._companions.get(actor.subject)
        started = self._started.get(actor.subject)
        entry = self.people.get(actor.subject)
        return (
            listed is not None
            and started is not None
            and entry is not None
            and actor.session is not None
            and hmac.compare_digest(actor.session.encode(), started.encode())
            and operation in listed
            and self._granted(entry, operation)
        )

    def _granted(self, entry: Mapping[str, object], operation: str) -> bool:
        return (self._worker and operation == SNAPSHOT) or super()._granted(
            entry, operation
        )


__all__ = [
    "DatabricksIdentities",
    "DatabricksPersonIdentities",
    "EffectivePeople",
    "JobIdentity",
    "TokenVault",
    "TokenVerifier",
    "Verified",
    "ForwardedCredentials",
    "WorkspaceMe",
]
