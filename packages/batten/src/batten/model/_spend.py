"""What an alias has spent, and the estimate held while a call runs (CONTRACT-024)."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class Budget:
    """At most `tokens` (input plus output) per alias in any `window_seconds`."""

    tokens: int
    window_seconds: float = 86_400.0


class SpendStore(Protocol):
    """Where the tokens each alias spent are counted.

    A call reserves its estimate before it is sent and settles what it used after, so calls
    that run at once cannot pass the budget together. A reservation nobody settles, because the
    host stopped, counts until its window passes."""

    async def reserve(self, alias: str, tokens: int, budget: Budget) -> str | None:
        """Hold `tokens`, and return the reservation; None, holding nothing, when the alias has
        less than that left in the window."""
        ...

    async def settle(self, alias: str, reservation: str, tokens: int) -> None:
        """Replace the estimate with what the call used. Zero gives it all back."""
        ...


class Spend:
    """`SpendStore` in memory: shared by every context of one host, forgotten on restart."""

    def __init__(self, clock: Clock = lambda: datetime.now(UTC)) -> None:
        self._clock = clock
        self._entries: dict[str, dict[str, tuple[datetime, int]]] = {}

    def used(self, alias: str, window: float) -> int:
        """Tokens spent or reserved in the last `window` seconds."""
        now = self._clock()
        live = {
            key: entry
            for key, entry in self._entries.get(alias, {}).items()
            if (now - entry[0]).total_seconds() < window
        }
        self._entries[alias] = live
        return sum(tokens for _, tokens in live.values())

    async def reserve(self, alias: str, tokens: int, budget: Budget) -> str | None:
        if self.used(alias, budget.window_seconds) + tokens > budget.tokens:
            return None
        reservation = uuid.uuid4().hex
        self._entries[alias][reservation] = (self._clock(), tokens)
        return reservation

    async def settle(self, alias: str, reservation: str, tokens: int) -> None:
        entries = self._entries.get(alias, {})
        found = entries.pop(reservation, None)
        if found is not None and tokens > 0:
            entries[reservation] = (found[0], tokens)
