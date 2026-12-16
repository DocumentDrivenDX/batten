"""What a host adds to an agent's frames, and the one span of an agent's model call."""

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

from ._reads import Asked

LOG = logging.getLogger("batten.tether")
UNKNOWN = "attributes"


@dataclass(frozen=True)
class AgentCall(Asked):
    """The frame that `Attributes` describes. It holds ids only, never an argument or text.

    `operation` is the declared operation a tool call or its refusal names. `agent` and `turn`
    are None when the frame's writer does not know them: a request about a session that Tether
    checks outside a turn names neither, and a refusal or state change names no turn. The
    session of a refused request is the one it asked for, which may be another person's.

    `query` reads a record as `actor`, also after the request or the turn has ended. When a query
    does not succeed, the attributes are omitted."""

    actor: Actor
    agent: str | None
    session: str
    turn: str | None
    operation: str | None = None


Attributes = Callable[[AgentCall], Awaitable[Mapping[str, object]]]
"""What a host adds to every frame of an agent and to the span of its model call, by slot name:
which workflow or engagement the session belongs to. The host keeps that relation itself. It is
asked once for each frame, and once for a model call."""


async def described(
    attributes: Attributes | None, call: AgentCall | None, seconds: float
) -> AuditFacts:
    """The call's facts. Attributes describe a call and never decide it: when they cannot be
    read in time, or are not valid slots, the frame says `attributes` is omitted. The function
    has a task of its own, so one that outlasts its cancellation holds nothing up."""
    if attributes is None or call is None:
        return call_facts((), {})
    asked = asyncio.create_task(_ask(attributes, call))
    try:
        done, _ = await asyncio.wait({asked}, timeout=max(seconds, 0))
    finally:
        asked.cancel()
    try:
        if not done:
            raise TimeoutError
        found = asked.result()
        return call_facts(attribute_slots({name: name for name in found}), found)
    except (Exception, asyncio.CancelledError) as error:
        LOG.warning("agent attributes unavailable: %s", type(error).__name__)
        return undescribed()


async def _ask(attributes: Attributes, call: AgentCall) -> dict[str, object]:
    return dict(await attributes(call))


def joined(facts: AuditFacts, known: AuditFacts | None) -> AuditFacts:
    """`facts` with the slots the binding itself sets, which win."""
    if known is not None:
        facts.attributes = {**facts.attributes, **known.attributes}
        facts.omitted = (*facts.omitted, *known.omitted)
    return facts


def undescribed() -> AuditFacts:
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
