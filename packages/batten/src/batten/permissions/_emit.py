from __future__ import annotations

from collections.abc import Mapping, Sequence

from ._project import State
from ._values import Event, digest


class Emitter:
    def __init__(self, state: State, at: str) -> None:
        self._seq, self._head, self._at = state.version, state.head, at
        self.events: list[Event] = []

    def add(
        self, kind: str, subject: str, actor: str, body: Mapping[str, object]
    ) -> None:
        self._seq += 1
        previous = self._head
        fields = [previous, self._seq, self._at, kind, subject, actor, body]
        self._head = digest(fields)
        self.events.append(
            Event(self._seq, self._at, kind, subject, actor, body, previous, self._head)
        )


def chain(events: Sequence[Event], head: str = "") -> bool:
    for e in events:
        fields = [head, e.seq, e.at, e.kind, e.subject, e.actor, e.body]
        if digest(fields) != e.hash:
            return False
        head = e.hash
    return True
