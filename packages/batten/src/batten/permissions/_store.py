from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ._values import Event, PermissionsError


class Store(Protocol):
    async def read(self, after: int, limit: int) -> Sequence[Event]: ...

    async def append(self, expected: int, events: Sequence[Event]) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._events: list[Event] = []

    async def read(self, after: int, limit: int) -> Sequence[Event]:
        return self._events[after : after + limit]

    async def append(self, expected: int, events: Sequence[Event]) -> None:
        if len(self._events) != expected:
            raise PermissionsError("approval_conflict")
        self._events.extend(events)
