"""The ledger's storage: an append-only event log with optimistic concurrency."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ._values import Event, PermissionsError


class Store(Protocol):
    async def read(self, after: int, limit: int) -> Sequence[Event]:
        """Events with `seq > after`, oldest first."""
        ...

    async def append(self, expected: int, events: Sequence[Event]) -> None:
        """Append atomically if the log's last `seq` is `expected`; otherwise raise
        `PermissionsError("approval_conflict")`."""
        ...


class MemoryStore:
    """For tests and single-process use; nothing survives the process."""

    def __init__(self) -> None:
        self._events: list[Event] = []

    async def read(self, after: int, limit: int) -> Sequence[Event]:
        return self._events[after : after + limit]

    async def append(self, expected: int, events: Sequence[Event]) -> None:
        if len(self._events) != expected:
            raise PermissionsError("approval_conflict")
        self._events.extend(events)
