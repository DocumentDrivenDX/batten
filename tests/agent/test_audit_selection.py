"""Which of Tether's audit records the sink declines before Tether queues them
(`accepts_audit`): exactly those `emit` would throw away, so a declined record is never one
that had to be written."""

from __future__ import annotations

import pytest
from agent_support import Frames
from batten.tether import ObservationsAudit
from pydantic import JsonValue
from tether.client import AuditContext, SelectiveAuditSink

CONTEXT = AuditContext(
    actor="alex", event_id="e1", session_id="s-1", spec_id="desk-assistant"
)


def gate(origin: str, allowed: bool, reason: str) -> dict[str, JsonValue]:
    return {
        "action": "read_session",
        "origin": origin,
        "allowed": allowed,
        "reason": reason,
    }


KEPT: list[tuple[str, dict[str, JsonValue]]] = [
    ("authorization", gate("client", True, "allowed")),  # a gate of a turn or a read
    ("authorization", gate("client", False, "other")),  # a refusal, whatever its reason
    ("authorization", gate("client", False, "denied")),
    ("authorization", gate("engine", True, "other")),  # an engine gate, not a follower's
    ("model_call", {"status": "completed"}),
    ("tool_call", {"status": "completed", "invocation_id": "i-1"}),
    ("confirmation", {"state": "requested"}),
    ("x.tether.turn_started", {}),
    ("turn_resumed", {}),
    ("turn_ended", {"stop_reason": "end_turn"}),
    ("session_closed", {}),
]
DECLINED: list[tuple[str, dict[str, JsonValue]]] = [
    ("authorization", gate("client", True, "other")),  # a follower's allowed gate
    ("session_started", {}),
    ("session_settings", {}),
    ("user_message", {}),
    ("assistant_message", {}),
    ("x.context.prepared", {}),
    ("x.model.prepared", {"status": "started"}),
    ("x.model.observed", {}),
    ("x.effects.resolved", {}),
    ("x.client.create_returned", {}),
]


def test_the_sink_is_selective() -> None:
    assert isinstance(ObservationsAudit(Frames()), SelectiveAuditSink)


@pytest.mark.parametrize(("kind", "detail"), KEPT + DECLINED)
async def test_a_record_is_declined_exactly_when_emit_would_write_no_frame(
    kind: str, detail: dict[str, JsonValue]
) -> None:
    frames = Frames()
    audit = ObservationsAudit(frames)
    accepted = audit.accepts_audit(context=CONTEXT, kind=kind, detail=detail)
    await audit.emit(context=CONTEXT, kind=kind, detail=dict(detail))
    assert await audit.aclose()
    assert type(accepted) is bool
    assert accepted == ((kind, detail) in KEPT)
    assert len(frames.items) == int(accepted)
