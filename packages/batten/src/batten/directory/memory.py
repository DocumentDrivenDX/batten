"""An identity directory held in memory, for tests and the local host."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from typing import TypeVar

from batten.contracts import Actor
from batten.directory import DirectoryError, Found, GroupIdentity, UserIdentity

__all__ = ["FixturePerson", "MemoryIdentityDirectory"]

VIEWS = frozenset({"self", "all"})
T = TypeVar("T", UserIdentity, GroupIdentity)


@dataclass(frozen=True)
class FixturePerson:
    """A declared person, the ids of their groups, and what they may see: `self` is themselves
    and their own groups, `all` is everyone and every group."""

    identity: UserIdentity
    groups: tuple[str, ...] = ()
    view: str = "self"


def _order(item: UserIdentity | GroupIdentity) -> tuple[str, str]:
    return (item.display_name or "").casefold(), item.id


def _page(items: list[T], start: int, count: int) -> Found[T]:
    end = start + count
    return Found(tuple(items[start:end]), end if end < len(items) else None)


def _holds(text: str | None, *names: str | None) -> bool:
    if text is None:
        return True
    wanted = text.casefold()
    return any(name is not None and wanted in name.casefold() for name in names)


class MemoryIdentityDirectory:
    """A `batten.directory.Backend` over a fixture that does not change. It does no I/O.

    `revoked` holds the subjects whose access has ended. It may change: each call reads it, and
    reports those people as not active.

    A person with the view `self` is refused every other read, the same for an id that exists
    and one that does not. Listings are ordered by display name, then id."""

    def __init__(
        self,
        people: Iterable[FixturePerson],
        groups: Iterable[GroupIdentity],
        revoked: Collection[str] = (),
    ) -> None:
        self._revoked = revoked
        listed, known = list(people), list(groups)
        self._people = {p.identity.id: p for p in listed}
        self._groups = {g.id: g for g in known}
        subjects = [p.identity.subject for p in listed if p.identity.subject]
        self._callers = {p.identity.subject: p for p in listed if p.identity.subject}
        if (
            len(self._people) != len(listed)
            or len(self._groups) != len(known)
            or len(self._callers) != len(subjects)
        ):
            raise ValueError("a fixture directory names an id or a subject twice")
        if any(p.view not in VIEWS for p in listed):
            raise ValueError("a fixture person's view is self or all")
        if any(not set(p.groups) <= set(self._groups) for p in listed):
            raise ValueError("a fixture person is in a group that is not declared")

    def own_id(self, actor: Actor) -> str | None:
        """The directory's id for the actor, as a host gives it to the client."""
        found = self._callers.get(actor.subject)
        return None if found is None else found.identity.id

    async def current(self, actor: Actor) -> UserIdentity:
        return self._identity(self._caller(actor))

    async def user(self, actor: Actor, id: str) -> UserIdentity | None:
        self._seen(actor, id)
        found = self._people.get(id)
        return None if found is None else self._identity(found)

    async def users(
        self,
        actor: Actor,
        start: int,
        count: int,
        *,
        text: str | None = None,
        group_id: str | None = None,
    ) -> Found[UserIdentity]:
        self._seen(actor)
        found = [
            self._identity(p)
            for p in self._people.values()
            if (group_id is None or group_id in p.groups)
            and _holds(text, p.identity.display_name, p.identity.login)
        ]
        return _page(sorted(found, key=_order), start, count)

    async def groups(
        self,
        actor: Actor,
        start: int,
        count: int,
        *,
        text: str | None = None,
        user_id: str | None = None,
    ) -> Found[GroupIdentity]:
        self._seen(actor, user_id)
        person = None if user_id is None else self._people.get(user_id)
        held = () if person is None else person.groups
        found = [
            g
            for g in self._groups.values()
            if (user_id is None or g.id in held) and _holds(text, g.display_name)
        ]
        return _page(sorted(found, key=_order), start, count)

    def _identity(self, person: FixturePerson) -> UserIdentity:
        found = person.identity
        return replace(found, active=False) if found.subject in self._revoked else found

    def _caller(self, actor: Actor) -> FixturePerson:
        found = self._callers.get(actor.subject)
        if found is None:
            raise DirectoryError("permission_denied")
        return found

    def _seen(self, actor: Actor, id: str | None = None) -> None:
        """Refuse the caller unless they see everyone or ask about themselves."""
        caller = self._caller(actor)
        if caller.view != "all" and caller.identity.id != id:
            raise DirectoryError("permission_denied")
