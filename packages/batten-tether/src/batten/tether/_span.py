"""The frames and the one span of an agent's model call, in the host's own `Observations`."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from batten.contracts import (
    Actor,
    AuditFacts,
    attribute_slots,
    audited,
    call_facts,
    outgoing_traceparent,
)

LOG = logging.getLogger("batten.tether")
UNKNOWN = "attributes"


@dataclass(frozen=True)
class AgentCall:
    """The model call that `Attributes` describes."""

    actor: Actor
    agent: str
    session: str
    turn: str


Attributes = Callable[[AgentCall], Awaitable[Mapping[str, object]]]
"""What a host adds to the audit frames and the span of an agent's model call, by slot name:
which workflow or engagement the session belongs to. The host keeps that relation itself."""


async def described(
    attributes: Attributes | None, call: AgentCall | None, seconds: float
) -> AuditFacts:
    """The call's facts. Attributes describe a call and never decide it: when they cannot be
    read in time, or are not valid slots, the frame says `attributes` is omitted."""
    if attributes is None or call is None:
        return call_facts((), {})
    try:
        async with asyncio.timeout(seconds):
            found = dict(await attributes(call))
        return call_facts(attribute_slots({name: name for name in found}), found)
    except Exception as error:
        LOG.warning("agent call attributes unavailable: %s", type(error).__name__)
        return call_facts(((UNKNOWN, UNKNOWN),), {})


class Capture(Protocol):
    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None: ...


@runtime_checkable
class Scoped(Protocol):
    def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AbstractAsyncContextManager[None]: ...


class CallSpan:
    """The span is held by a task of its own. A model call is an async generator: whoever
    reads it may close it from another task, and a scope must be left where it was entered."""

    def __init__(
        self,
        observations: Capture,
        actor: Actor,
        operation: str,
        invocation: str,
        facts: AuditFacts,
    ) -> None:
        self._observations, self._call = observations, (actor, operation, invocation)
        self.facts = facts
        self._ended = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def traceparent(self) -> str | None:
        with audited(self.facts):
            return outgoing_traceparent()

    async def open(self) -> None:
        """A provider that keeps no spans opens none. One that fails to open refuses."""
        if not isinstance(self._observations, Scoped):
            return
        opened = asyncio.Event()
        self._task = asyncio.create_task(self._hold(self._observations, opened))
        waiting = asyncio.create_task(opened.wait())
        try:
            await asyncio.wait(
                {self._task, waiting}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            waiting.cancel()
        if not opened.is_set():
            failed, self._task = self._task, None
            await failed

    async def _hold(self, observations: Scoped, opened: asyncio.Event) -> None:
        with audited(self.facts):
            async with observations.scope(*self._call):
                opened.set()
                await self._ended.wait()

    async def capture(self, status: str) -> None:
        with audited(self.facts):
            await self._observations.capture(*self._call, status, False)

    async def finish(self, status: str) -> None:
        """End the span and record how the call ended, which it does even when the span fails."""
        try:
            await self.close()
        finally:
            await self.capture(status)

    async def close(self) -> None:
        self._ended.set()
        if self._task is not None:
            await self._task
