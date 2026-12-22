"""Shared fabricated people and rules for the invitation tests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from batten.invitations import Person, Request, RoleRule, Rules, Scope, Store
from batten.invitations.memory import MemoryStore

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ROOM = Scope("room", "room-1")
OTHER_ROOM = Scope("room", "room-2")
HOST = Person("user:host@example.test", "1001", "host@example.test")
ANA = Person("user:ana@example.test", "2001", "ana@example.test")
BEN = Person("user:ben@example.test", "2002", "ben@example.test")
CAL = Person("user:cal@example.test", "2003", "cal@example.test")
RULES = Rules(
    roles={
        "guest": RoleRule(
            inviters=frozenset({"organizer"}),
            scope_kinds=frozenset({"room"}),
            fields=("title",),
        ),
        "member": RoleRule(
            inviters=frozenset({"organizer"}),
            scope_kinds=frozenset({"room"}),
            shareable=True,
        ),
    },
    max_lifetime=timedelta(days=30),
    max_uses=50,
)
ORGANIZER = frozenset({"organizer"})


def for_ana(
    *,
    role: str = "guest",
    scope: Scope = ROOM,
    lifetime: timedelta = timedelta(days=7),
    email: str | None = "Ana@Example.test",
    uses: int = 1,
) -> Request:
    return Request(role, scope, lifetime, email, uses)


def shared(uses: int = 2) -> Request:
    return Request("member", ROOM, timedelta(days=7), uses=uses)


STORES: dict[str, Callable[[], Store]] = {"memory": MemoryStore}
