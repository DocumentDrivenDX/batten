"""Tether's audit records written to the host's `Observations` (CONTRACT-033 audit).

Tether's records are metadata only; the sink keeps scalar codes and counts and drops
anything else, so a frame never carries message, argument, result or reply text."""

from __future__ import annotations

from collections.abc import Mapping

from batten.contracts import Actor as HostActor
from pydantic import JsonValue

from tether.client import AuditContext

from ._model import Capture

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


class ObservationsAudit:
    """`tether.client.AuditSink` over the host's required capture."""

    def __init__(self, capture: Capture) -> None:
        self._capture = capture

    async def emit(
        self, *, context: AuditContext, kind: str, detail: dict[str, JsonValue]
    ) -> None:
        operation = KINDS.get(kind)
        if operation is None:
            return
        spec = context.spec_id or "unknown"
        await self._capture.capture(
            HostActor(context.principal or context.actor),
            f"{operation}:{spec}",
            context.session_id or context.event_id,
            status_of(kind, detail),
            False,
        )
