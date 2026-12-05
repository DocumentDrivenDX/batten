"""Per-source concurrency, a per-minute rate and refusal alerts, shared by one host."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from ._values import BrowserError, Limits

ALERT_AFTER = 5
Clock = Callable[[], float]
Alert = Callable[[str, int], None]


class Throttle:
    """The operator-wide cap, each source's running count and start times, and the
    operator's switch to suspend one source without touching the others."""

    def __init__(
        self,
        operator_concurrency: int = 8,
        clock: Clock = time.monotonic,
        alert: Alert | None = None,
    ) -> None:
        self._cap, self._clock, self._alert = operator_concurrency, clock, alert
        self._running: dict[str, int] = {}
        self._starts: dict[str, deque[float]] = {}
        self._refusals: dict[str, deque[float]] = {}
        self._suspended: set[str] = set()

    def suspend(self, source: str) -> None:
        self._suspended.add(source)

    def resume(self, source: str) -> None:
        self._suspended.discard(source)

    def acquire(self, source: str, limits: Limits) -> None:
        if source in self._suspended:
            raise BrowserError("permission_denied", source)
        now, starts = self._clock(), self._starts.setdefault(source, deque())
        while starts and now - starts[0] >= 60:
            starts.popleft()
        if (
            self._running.get(source, 0) >= limits.concurrency
            or sum(self._running.values()) >= self._cap
            or len(starts) >= limits.per_minute
        ):
            raise BrowserError("render_limit", source)
        starts.append(now)
        self._running[source] = self._running.get(source, 0) + 1

    def release(self, source: str) -> None:
        self._running[source] = max(0, self._running.get(source, 1) - 1)

    def refused(self, source: str) -> None:
        """Count a blocked render; repeated ones in a minute call the operator's alert."""
        now, seen = self._clock(), self._refusals.setdefault(source, deque())
        seen.append(now)
        while seen and now - seen[0] >= 60:
            seen.popleft()
        if len(seen) >= ALERT_AFTER and self._alert is not None:
            self._alert(source, len(seen))
