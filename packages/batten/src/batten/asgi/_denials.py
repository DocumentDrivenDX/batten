"""Audit of requests refused before any operation call exists."""

from __future__ import annotations

import time
import uuid
import weakref
from collections.abc import Callable
from dataclasses import replace

from batten.contracts import Actor, AuditFacts, Observations, audit_facts, audited
from batten.runtime import Host

LIMIT = 10
WINDOW_SECONDS = 60.0


class IngressDenials:
    """Captures `identity:refused` with a reason, at most `LIMIT` frames per reason and
    minute, so a client without a session cannot fill the log. The last frame before the
    limit carries `limit_reached`; the next one after it states how many were `suppressed`.
    The refusal stands whether or not its capture succeeds. Every route of a host takes its
    limiter from `shared`, so the limit is the host's and not each route's."""

    def __init__(
        self,
        observations: Observations,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._observations, self._monotonic = observations, monotonic
        self._windows: dict[str, tuple[float, int]] = {}

    @classmethod
    def shared(cls, host: Host) -> IngressDenials:
        """The one limiter of `host`."""
        found = _BY_HOST.get(host)
        if found is None:
            found = _BY_HOST[host] = cls(host.services.observations)
        return found

    async def refuse(self, reason: str, actor: Actor | None = None) -> None:
        now = self._monotonic()
        started, count = self._windows.get(reason, (now, 0))
        attributes: dict[str, str | int | bool] = {}
        if now - started >= WINDOW_SECONDS:
            if count > LIMIT:
                attributes["suppressed"] = count - LIMIT
            started, count = now, 0
        self._windows[reason] = (started, count + 1)
        if count >= LIMIT:
            return
        if count == LIMIT - 1:
            attributes["limit_reached"] = True
        try:
            with audited(replace(audit_facts() or AuditFacts(), attributes=attributes)):
                await self._observations.capture(
                    actor or Actor("unauthenticated", kind="service"),
                    "identity:refused",
                    uuid.uuid4().hex,
                    reason,
                    False,
                )
        except (OSError, RuntimeError):
            pass


_BY_HOST: weakref.WeakKeyDictionary[Host, IngressDenials] = weakref.WeakKeyDictionary()
