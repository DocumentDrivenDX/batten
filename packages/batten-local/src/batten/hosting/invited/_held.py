"""The people a door other than the roster let in, held for one read at a time."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from batten.contracts import Actor


@dataclass(frozen=True)
class Guest:
    """Somebody a group admitted, as the workspace last described them. They are admitted until
    `until`. Their entry is kept for one more window, so that a call which was just allowed
    still finds it."""

    session: str
    entry: Mapping[str, Any]
    until: float

    def ended(self, now: float) -> Guest:
        return replace(self, until=min(self.until, now))


class Guests:
    """The people a group admitted, by subject. The worker reads from a thread of its own, so
    nothing here iterates over what the host may be changing."""

    def __init__(self, window: float, clock: Callable[[], float]) -> None:
        self._held: dict[str, Guest] = {}
        self._window, self._clock = window, clock

    def admitted(self, actor: Actor) -> bool:
        held = self._held.get(actor.subject)
        return (
            held is not None
            and held.session == actor.session
            and held.until > self._clock()
        )

    def entry(self, subject: str) -> dict[str, Any] | None:
        """The entry of somebody admitted now or up to one window ago."""
        held = self._held.get(subject)
        if held is None or held.until + self._window <= self._clock():
            return None
        return dict(held.entry)

    def subjects(self) -> list[str]:
        return [s for s in list(self._held) if self.entry(s) is not None]

    def keep(self, subject: str, held: Guest) -> None:
        self._held[subject] = held

    def end(self, actor: Actor) -> None:
        held = self._held.get(actor.subject)
        if held is not None and held.session == actor.session:
            self._held[actor.subject] = held.ended(self._clock())

    def prune(self) -> None:
        for subject in list(self._held):
            if self.entry(subject) is None:
                self._held.pop(subject, None)

    def clear(self) -> None:
        self._held.clear()
