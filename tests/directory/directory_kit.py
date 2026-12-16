"""Directory providers built from the shared fixture, and a way to call one as a hook does."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, cast

from batten.capabilities import (
    DirectoryBindingConfig,
    HostCapabilities,
    InvocationContext,
    PermissionBindingConfig,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.directory import Backend, Found, UserIdentity
from batten.directory.memory import MemoryIdentityDirectory
from directory_people import GROUPS, PEOPLE

ALL = ("self", "people", "groups", "members")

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
    gate: Gate = field(default_factory=Gate)
    capture: Capture = field(default_factory=Capture)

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
