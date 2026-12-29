from __future__ import annotations

import copy
import math
import secrets
import time
from collections.abc import Collection, Mapping
from typing import cast

from batten.contracts import Actor


class LocalIdentities:
    def __init__(
        self,
        people: Mapping[str, Mapping[str, object]],
        *,
        max_sessions: int,
        ttl_seconds: float,
        roles: Collection[str] = (),
    ):
        if (
            type(max_sessions) is not int
            or max_sessions < 1
            or type(ttl_seconds) not in {int, float}
            or not math.isfinite(ttl_seconds)
            or ttl_seconds <= 0
        ):
            raise ValueError("finite positive local session limits required")
        self._people = copy.deepcopy(dict(people))
        for entry in self._people.values():
            held = entry.get("roles", [])
            if not isinstance(held, list) or any(type(r) is not str for r in held):
                raise ValueError("a person's roles must be a list of names")
            if undeclared := sorted(set(held) - set(roles)):
                raise ValueError(
                    f"undeclared roles in people: {', '.join(undeclared)};"
                    " name them in LocalApplication.roles"
                )
        self.max_sessions, self.ttl = max_sessions, ttl_seconds
        self.sessions: dict[str, tuple[str, float]] = {}
        self._service: dict[str, str] = {}
        self._companions: dict[str, tuple[str, frozenset[str]]] = {}
        self.revoked: set[str] = set()
        self.ids: Mapping[str, str] = {}

    def permanent_id(self, actor: Actor) -> str | None:
        return self.ids.get(actor.subject) if actor.kind == "person" else None

    def login(self, subject: str) -> str | None:
        self.sessions = {
            key: value
            for key, value in self.sessions.items()
            if value[1] > time.monotonic()
        }
        if (
            subject not in self._people
            or subject in self.revoked
            or len(self.sessions) >= self.max_sessions
        ):
            return None
        cookie = secrets.token_urlsafe(32)
        self.sessions[cookie] = (subject, time.monotonic() + self.ttl)
        return cookie

    def service(self, subject: str) -> Actor | None:
        if subject not in self._people or subject in self.revoked:
            return None
        reference = secrets.token_urlsafe(32)
        self._service[reference] = subject
        return Actor(subject, reference, "batch")

    def companion(self, subject: str, operations: frozenset[str]) -> Actor | None:
        """The actor of an application's own server for this start (SD-023), limited to the
        operations its release lists. It is a service actor, never reachable from a cookie;
        a new start replaces the last one's."""
        if subject not in self._people or subject in self.revoked:
            return None
        reference = secrets.token_urlsafe(32)
        self._companions[subject] = (reference, operations)
        return Actor(subject, reference, "service")

    def release(self, actor: Actor) -> None:
        self._service.pop(actor.session or "", None)

    def entry(self, subject: str) -> Mapping[str, object] | None:
        return None if subject in self.revoked else self._people.get(subject)

    def can(self, subject: str, operation: str) -> bool:
        person = self.entry(subject)
        return person is not None and operation in cast(list[str], person["operations"])

    def resolve(self, cookie: str | None) -> Actor | None:
        service = self._service.get(cookie or "")
        if service is not None and service not in self.revoked:
            return Actor(service, cookie, "batch")
        value = self.sessions.get(cookie or "")
        if value is None or value[1] <= time.monotonic() or value[0] in self.revoked:
            return None
        return Actor(value[0], cookie)

    def logout(self, cookie: str | None) -> None:
        self.sessions.pop(cookie or "", None)

    def revoke(self, subject: str) -> None:
        self.revoked.add(subject)

    def profile(self, actor: Actor) -> Mapping[str, object]:
        profile = cast(Mapping[str, object], self._people[actor.subject]["profile"])
        return {**profile, "id": actor.subject}

    async def still_admitted(self, actor: Actor) -> bool:
        """A companion's (SD-023) session lasts for its start; anyone else must
        hold an open, unrevoked session equal to this actor."""
        if actor.kind == "service":
            held = self._companions.get(actor.subject)
            return (
                held is not None
                and actor.session is not None
                and actor.subject not in self.revoked
                and secrets.compare_digest(actor.session, held[0])
            )
        return self.resolve(actor.session) == actor

    async def check(self, actor: Actor, operation: str) -> bool:
        if actor.kind == "service":
            held = self._companions.get(actor.subject)
            return (
                held is not None
                and actor.session is not None
                and actor.subject not in self.revoked
                and secrets.compare_digest(actor.session, held[0])
                and operation in held[1]
                and operation
                in cast(list[str], self._people[actor.subject]["operations"])
            )
        if not await self.still_admitted(actor):
            return False
        return operation in cast(list[str], self._people[actor.subject]["operations"])
