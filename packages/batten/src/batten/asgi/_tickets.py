"""What a transfer token stands for, and where a host keeps the pending ones."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import Actor, ArtifactRef
from batten.storage import Absent, Any, ObjectStore


@dataclass(frozen=True)
class TransferTicket:
    """One upload or download that a declared operation granted to one person."""

    actor: Actor
    application: ArtifactRef
    operation: str
    request_id: str
    resource: str
    key: str
    media_type: str
    size_bytes: int | None  # set for an upload
    disposition: str = ""
    assigned: bool = False  # `key` is the id of an object the host named

    @property
    def upload(self) -> bool:
        return self.size_bytes is not None


@dataclass(frozen=True)
class TransferLimits:
    """How long a token waits, and how many may wait in all and for each person."""

    ttl_seconds: float = 60.0
    max_pending: int = 1024
    max_pending_per_person: int = 32

    def __post_init__(self) -> None:
        if (
            not 0 < self.ttl_seconds <= 3600
            or min(self.max_pending, self.max_pending_per_person) < 1
        ):
            raise ValueError("positive bounded transfer limits required")


class TransferTokens(Protocol):
    """Pending tokens. A store that cannot answer raises `StorageError("unavailable")`."""

    async def add(
        self, token: str, ticket: TransferTicket, limits: TransferLimits
    ) -> bool:
        """Keep the token until it expires; False when too many are pending."""
        ...

    async def take(self, token: str) -> TransferTicket | None:
        """Remove the token and return its ticket: to one caller only, and to nobody once it
        has expired."""
        ...


class TransferStores(Protocol):
    """The storage of one transfer's scope (`HostCapabilities.stores.transfer`)."""

    def open(self, resource: str, assigned: bool) -> tuple[ObjectStore, Absent | Any]:
        """The store that reaches the ticket's object, and an upload's write condition."""
        ...


class MemoryTokens:
    """Tokens of one process: a restart drops them all."""

    def __init__(self) -> None:
        self._held: dict[str, tuple[float, TransferTicket]] = {}

    async def add(
        self, token: str, ticket: TransferTicket, limits: TransferLimits
    ) -> bool:
        now = time.monotonic()
        self._held = {t: v for t, v in self._held.items() if v[0] > now}
        mine = sum(
            t.actor.subject == ticket.actor.subject for _, t in self._held.values()
        )
        if len(self._held) >= limits.max_pending or mine >= (
            limits.max_pending_per_person
        ):
            return False
        self._held[token] = (now + limits.ttl_seconds, ticket)
        return True

    async def take(self, token: str) -> TransferTicket | None:
        # Nothing awaits between the lookup and the removal, so two requests never share one.
        expires, ticket = self._held.pop(token, (0.0, None))
        return ticket if expires > time.monotonic() else None
