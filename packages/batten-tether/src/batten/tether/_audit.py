"""Tether's audit records written to the host's `Observations` (CONTRACT-033 audit).

Tether's records are metadata only; the sink keeps scalar codes and counts and drops
anything else, so a frame never carries message, argument, result or reply text."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext

from batten.contracts import Actor as HostActor
from batten.contracts import AuditFacts, audited
from pydantic import JsonValue

from tether.client import AuditContext

from ._policy import SessionActors
from ._span import AgentCall, Attributes, Capture, described, joined, undescribed

LOG = logging.getLogger("batten.tether")
BACKLOG = 256
CLOSE_SECONDS = 5.0
WRITE_SECONDS = 5.0
Frame = tuple[HostActor, str, str, str, bool]
KINDS = {
    "authorization": "agent:authorization",
    "model_call": "agent:model_call",
    "tool_call": "agent:tool_call",
    "confirmation": "agent:approval",
    "x.tether.turn_started": "agent:turn",
    "turn_resumed": "agent:turn",
    "turn_ended": "agent:turn",
    "session_closed": "agent:session",
}
FIELDS = (
    "action",
    "allowed",
    "reason",
    "message_count",
    "first_position",
    "last_position",
    "status",
    "state",
    "stop_reason",
    "finish_reason",
    "effect",
    "tool",
    "invocation_id",
    "source_turn_id",
    "phase_turn_id",
    "model_call_id",
    "attempt_id",
    "usage_complete",
)
MAX_VALUE = 96


def _scalar(name: str, value: object) -> str | None:
    if isinstance(value, bool):
        return f"{name}={str(value).lower()}"
    if isinstance(value, int) or (isinstance(value, str) and len(value) <= MAX_VALUE):
        return f"{name}={value}"
    return None


def status_of(kind: str, detail: Mapping[str, JsonValue]) -> str:
    """Tether's codes and ids, plus the token counts of a model call's nested `usage`."""
    parts = [kind.removeprefix("x.tether.")]
    parts += [p for n in FIELDS if (p := _scalar(n, detail.get(n))) is not None]
    usage = detail.get("usage")
    if isinstance(usage, dict):
        for name, short in (("input_tokens", "in"), ("output_tokens", "out")):
            if (part := _scalar(short, usage.get(name))) is not None:
                parts.append(part)
    return " ".join(parts)


def _followed(kind: str, detail: Mapping[str, JsonValue]) -> bool:
    """An allowed gate of a follower's stream (`FOLLOWED`), which has rows of its own. Tether
    says `other` for that reason, and batten allows with no other reason Tether does not know."""
    return (
        kind == "authorization"
        and detail.get("origin") == "client"
        and detail.get("allowed") is True
        and detail.get("reason") == "other"
    )


def _kept(kind: str, detail: Mapping[str, JsonValue]) -> bool:
    """Whether a record of Tether's becomes a frame. Every other record is thrown away: a kind
    outside `KINDS` (context, attempt, receipt, effect, message, session-start and client-call
    records), which batten has never written, and an allowed gate of a follower's stream, whose
    row batten writes itself (`followed`)."""
    return kind in KINDS and not _followed(kind, detail)


class ObservationsAudit:
    """`tether.client.SelectiveAuditSink` over the host's required capture.

    Tether delivers one record at a time and gives up on it after a time limit, so a slow
    `attributes` must not hold a delivery: the frame would be lost. Each frame is described in
    the background, all at once, and written in the order Tether gave it. When `BACKLOG`
    frames wait, the questions still open are dropped (`attributes` omitted), so frames can
    be lost only to a slow log, as without attributes."""

    def __init__(
        self,
        capture: Capture,
        attributes: Attributes | None = None,
        attributes_seconds: float = 2.0,
        *,
        actors: SessionActors | None = None,
        operations: Mapping[tuple[str, str], str] | None = None,
    ) -> None:
        """`operations` names the declared operation of each `(agent, tool)`."""
        self._capture = capture
        self._attributes, self._seconds = attributes, attributes_seconds
        self._actors = actors or SessionActors()
        self._operations = dict(operations or {})
        self._asking: set[asyncio.Task[AuditFacts]] = set()
        self._writing: set[asyncio.Task[None]] = set()
        self._last: asyncio.Task[None] | None = None
        self.failed = 0  # background writes that the log refused

    async def describing(self, call: AgentCall) -> AbstractContextManager[None]:
        """The context to write one frame in, for a frame the binding writes itself."""
        if self._attributes is None:
            return nullcontext()
        return audited(await described(self._attributes, call, self._seconds))

    def accepts_audit(
        self, *, context: AuditContext, kind: str, detail: Mapping[str, JsonValue]
    ) -> bool:
        """Tether asks before it queues a record: one `emit` would throw away is declined, so it
        never takes one of Tether's `max_pending_events` slots. A follower replaying a session
        asks a gate for each event, and those records filled the queue, which then dropped
        records that had to be written. The answer is `emit`'s own rule, from the arguments."""
        del context
        return _kept(kind, detail)

    async def emit(
        self, *, context: AuditContext, kind: str, detail: dict[str, JsonValue]
    ) -> None:
        if not _kept(kind, detail):
            return
        operation = KINDS[kind]
        spec = context.spec_id or "unknown"
        actor = HostActor(context.principal or context.actor)
        invocation = context.session_id or context.event_id
        status = status_of(kind, detail)
        frame = (actor, f"{operation}:{spec}", invocation, status, False)
        if self._attributes is None:
            await self._capture.capture(*frame)
            return
        await self._queue(self._attributes, self._call(actor, context, detail), frame)

    async def followed(
        self, actor: HostActor, resource: str, session: str | None, what: str
    ) -> None:
        """The row of a follower's stream, written before this returns, or an error. It stands
        for the checks the stream made, so it has their name and takes one lookup."""
        call = AgentCall(actor, None, session, None) if session is not None else None
        status = f"authorization action=read_session allowed=true reason=allowed {what}"
        with audited(await described(self._attributes, call, self._seconds)):
            async with asyncio.timeout(WRITE_SECONDS):
                await self._capture.capture(
                    actor,
                    "agent:authorization:unknown",
                    session or resource,
                    status,
                    False,
                )

    async def refused(
        self,
        actor: HostActor,
        resource: str,
        session: str | None,
        status: str,
        facts: AuditFacts,
    ) -> None:
        """The frame of a policy gate that refuses. A gate has a time limit of Tether's, and one
        that ran out would hide the refusal, so a lookup never holds the gate up. `facts` name
        the refused resource and are kept beside the attributes."""
        # The request names no agent.
        frame = (actor, "agent:refusal:unknown", session or resource, status, False)
        if self._attributes is None:
            with audited(facts):
                await self._capture.capture(*frame)
            return
        call = AgentCall(actor, None, session, None) if session is not None else None
        await self._queue(self._attributes, call, frame, facts)

    async def _queue(
        self,
        attributes: Attributes,
        call: AgentCall | None,
        frame: Frame,
        known: AuditFacts | None = None,
    ) -> None:
        asking = asyncio.create_task(described(attributes, call, self._seconds))
        self._asking.add(asking)
        asking.add_done_callback(self._asking.discard)
        writing = asyncio.create_task(self._write(self._last, asking, frame, known))
        self._writing.add(writing)
        writing.add_done_callback(self._writing.discard)
        self._last = writing
        if len(self._writing) > BACKLOG:
            for waiting in self._asking:
                waiting.cancel()
            await asyncio.wait({writing})

    def _call(
        self, actor: HostActor, context: AuditContext, detail: Mapping[str, JsonValue]
    ) -> AgentCall | None:
        """None for a request that names no session, such as creating one."""
        session, agent = context.session_id, context.spec_id
        if session is None:
            return None
        known = self._actors.get(session, actor.subject)
        turn, tool = detail.get("phase_turn_id"), detail.get("tool")
        return AgentCall(
            known.actor if known is not None else actor,
            agent,
            session,
            turn if isinstance(turn, str) else None,
            self._operations.get((agent or "", str(tool))),
        )

    async def _write(
        self,
        before: asyncio.Task[None] | None,
        asking: asyncio.Task[AuditFacts],
        frame: Frame,
        known: AuditFacts | None,
    ) -> None:
        await asyncio.wait({asking} if before is None else {asking, before})
        facts = undescribed() if asking.cancelled() else asking.result()
        try:
            with audited(joined(facts, known)):
                await self._capture.capture(*frame)
        except Exception as error:
            self.failed += 1
            LOG.warning("agent frame not recorded: %s", type(error).__name__)

    async def aclose(self) -> bool:
        """Write what Tether has already delivered. False when the log did not take it in time."""
        if self._last is not None:
            await asyncio.wait({self._last}, timeout=self._seconds + CLOSE_SECONDS)
        if self._writing:
            LOG.warning("agent frames not recorded at close: %d", len(self._writing))
        return not self._writing
