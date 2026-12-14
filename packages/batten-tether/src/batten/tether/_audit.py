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
    "outcome",
    "tool",
    "invocation_id",
    "turn_id",
    "input_tokens",
    "output_tokens",
)
MAX_VALUE = 96


def status_of(kind: str, detail: Mapping[str, JsonValue]) -> str:
    parts = [kind.removeprefix("x.tether.")]
    for name in FIELDS:
        value = detail.get(name)
        if isinstance(value, bool):
            parts.append(f"{name}={str(value).lower()}")
        elif isinstance(value, int) or (
            isinstance(value, str) and len(value) <= MAX_VALUE
        ):
            parts.append(f"{name}={value}")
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
