"""Directory providers built from the shared fixture, and a way to call one as a hook does."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any, cast

from batten.capabilities import (
    DirectoryBindingConfig,
    HostCapabilities,
    InvocationContext,
    PermissionBindingConfig,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.directory import Backend, Found, IdentityDirectory, UserIdentity
from batten.directory.memory import FixturePerson, MemoryIdentityDirectory
from batten.hosting.local._directory import actors_directory, people_directory
from batten.hosting.local._release_entitlements import fixture_groups
from directory_people import GROUPS, LOCAL, LOCAL_PEOPLE, PEOPLE, SHARED, Cast

ALL = ("self", "people", "groups", "members")

Call = Callable[[IdentityDirectory, Cast], Awaitable[Any]]
CALLS: dict[str, tuple[str, str, Call]] = {
    "current": (
        "self",
        "get_current_user_identity",
        lambda d, _: d.get_current_user_identity(),
    ),
    "everyone": (
        "people",
        "list_user_identities",
        lambda d, _: d.list_user_identities(),
    ),
    "members": (
        "members",
        "list_user_identities",
        lambda d, c: d.list_user_identities(group_id=c.group_ids[1]),
    ),
    "find people": (
        "people",
        "find_user_identities",
        lambda d, _: d.find_user_identities("plain"),
    ),
    "by id": (
        "people",
        "get_user_by_id",
        lambda d, c: d.get_user_by_id(c.kim.identity.id),
    ),
    "every group": ("groups", "list_groups", lambda d, _: d.list_groups()),
    "find groups": ("groups", "find_groups", lambda d, _: d.find_groups("review")),
    "groups of another": (
        "members",
        "get_groups_by_user_id",
        lambda d, c: d.get_groups_by_user_id(c.kim.identity.id),
    ),
}
"""Each call with its grant and its method. The second argument says who is who."""

WRONG: dict[str, Any] = {
    "nothing": None,
    "a list": [],
    "another type": Found(("Ada",)),
    "an empty id": Found((UserIdentity(""),)),
    "too many": Found(tuple(UserIdentity(str(n)) for n in range(101))),
    "no progress": Found((), 0),
    "too far": Found((), 101),
    "a person with a bad field": UserIdentity("1", active=cast(Any, "yes")),
}
"""Answers that no listing of at most 100 entries from the start can have."""


@dataclass
class Capture:
    """The host's audit: `(actor, operation, status)` frames. `fail` names the status prefix
    that cannot be written."""

    frames: list[tuple[Actor, str, str]] = field(default_factory=list)
    fail: str | None = None

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        assert invocation == "req-1" and mutation is False
        if self.fail is not None and status.startswith(self.fail):
            raise RuntimeError("the audit store is down")
        self.frames.append((actor, operation, status))


@dataclass
class Gate:
    live: bool = True

    def scope_active(self, scope: ExecutionScope) -> bool:
        return self.live


class Watched:
    """Counts what reaches the provider, and can stand in for its answer."""

    def __init__(self, inner: Backend) -> None:
        self._inner = inner
        self.asked = 0
        self.instead: Callable[[], Awaitable[Any]] | None = None

    async def _pass(self, call: Callable[[], Awaitable[Any]]) -> Any:
        self.asked += 1
        await asyncio.sleep(0)  # so that calls made at once overlap
        return await (self.instead or call)()

    async def current(self, actor: Actor) -> Any:
        return await self._pass(lambda: self._inner.current(actor))

    async def user(self, actor: Actor, id: str) -> Any:
        return await self._pass(lambda: self._inner.user(actor, id))

    async def users(self, actor: Actor, start: int, count: int, **which: Any) -> Any:
        return await self._pass(lambda: self._inner.users(actor, start, count, **which))

    async def groups(self, actor: Actor, start: int, count: int, **which: Any) -> Any:
        return await self._pass(
            lambda: self._inner.groups(actor, start, count, **which)
        )


@dataclass
class Kit:
    """One provider, what the host around it knows, and the audit."""

    backend: Watched
    own_id: Callable[[Actor], str | None]
    reported_groups: Callable[[Actor], set[str]]
    """The group ids the host's identity provider reports for a person."""
    cast: Cast = SHARED
    gate: Gate = field(default_factory=Gate)
    capture: Capture = field(default_factory=Capture)

    @property
    def ada(self) -> FixturePerson:
        """Sees everyone."""
        return self.cast.ada

    @property
    def sam(self) -> FixturePerson:
        """Sees only themselves and their own groups."""
        return self.cast.sam

    def invocation(
        self,
        actor: Actor,
        read: tuple[str, ...] = ALL,
        permissions: PermissionBindingConfig | None = None,
    ) -> InvocationContext:
        """The context of one invocation, as a hook gets it."""
        caps = HostCapabilities(
            self.gate,
            self.capture,
            {"directory": {"read": list(read)}} if read else {},
            directory=DirectoryBindingConfig(self.backend, self.own_id),
            permissions=permissions,
        )
        return caps.context(
            ExecutionScope(ArtifactRef("admin", "d"), actor, "req-1", 10**9, "l")
        )


def memory() -> Kit:
    directory = MemoryIdentityDirectory(PEOPLE, GROUPS)
    held = {p.identity.subject: set(p.groups) for p in PEOPLE}
    return Kit(Watched(directory), directory.own_id, lambda a: held[a.subject])


def local_people() -> Kit:
    """As `LocalRuntime` builds it. Kim is revoked, which is what not active means there."""
    people = {
        p.identity.id: {
            "profile": {"name": p.identity.display_name},
            **({"directory": "all"} if p.view == "all" else {}),
        }
        for p in LOCAL_PEOPLE
    }
    people["worker"] = {"profile": {"name": "Plain worker"}}  # what jobs run as
    memberships: dict[str, list[str]] = {g.id: [] for g in LOCAL.groups}
    for p in LOCAL_PEOPLE:
        for group in p.groups:
            memberships[group].append(p.identity.id)
    memberships[LOCAL.groups[1].id].append("worker")
    revoked = {LOCAL.kim.identity.id}
    return _local(
        people_directory(people, memberships, "worker", revoked),
        lambda a: {g for g, held in memberships.items() if a.subject in held},
    )


def local_actors() -> Kit:
    """As `batten run` builds it for a prepared release, where no group can be empty."""
    actors: dict[str, dict[str, Any]] = {
        p.identity.id: {
            "id": p.identity.id,
            "name": p.identity.display_name,
            "roles": [],
            "groups": list(p.groups),
            **({"directory": "all"} if p.view == "all" else {}),
        }
        for p in LOCAL_PEOPLE
    }
    binding = actors_directory(actors, {LOCAL.kim.identity.id})
    kit = _local(binding, lambda a: set(fixture_groups(actors, a)))
    held = {g for p in LOCAL_PEOPLE for g in p.groups}
    kit.cast = replace(LOCAL, groups=tuple(g for g in LOCAL.groups if g.id in held))
    return kit


def _local(
    binding: DirectoryBindingConfig, reported: Callable[[Actor], set[str]]
) -> Kit:
    assert binding.own_id is not None
    return Kit(Watched(binding.backend), binding.own_id, reported, cast=LOCAL)
