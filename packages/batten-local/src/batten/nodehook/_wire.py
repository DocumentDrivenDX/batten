"""Protocol `batten.hook.node/1`: one JSON object per line, and the checks on what crosses."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from batten.contracts import OperationCall, OperationOutcome

PROTOCOL = "batten.hook.node/1"
STATUSES = frozenset({
    "succeeded",
    "denied",
    "invalid",
    "precondition_failed",
    "unavailable",
    "uncertain",
})
OUTCOME_FIELDS = frozenset({"status", "invocation", "result", "code"})
Message = dict[str, object]


@dataclass(frozen=True)
class Limits:
    """Bounds for one call: bytes per message either way, messages from the hook, stderr kept."""

    message_bytes: int = 1_048_576
    messages: int = 1_000
    stderr_bytes: int = 16_384

    def __post_init__(self) -> None:
        if (
            type(self.message_bytes) is not int
            or type(self.messages) is not int
            or type(self.stderr_bytes) is not int
            or self.message_bytes < 4096
            or self.messages < 1
            or self.stderr_bytes < 0
        ):
            raise ValueError("invalid node hook limits")


class HookFailure(Exception):
    """The process broke the protocol, passed a bound or stopped. `reason` is diagnosis only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Oversize(HookFailure):
    def __init__(self) -> None:
        super().__init__("message_limit")


class Refused(Exception):
    """A capability refusal the hook receives as `{ok: false, error: code}`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _no_constant(name: str) -> object:
    raise ValueError(name)


def decode(line: bytes) -> Message:
    """A message from the hook: a JSON object carrying this protocol and a type."""
    try:
        value = json.loads(line, parse_constant=_no_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise HookFailure("malformed") from None
    if (
        not isinstance(value, dict)
        or value.get("protocol") != PROTOCOL
        or not isinstance(value.get("type"), str)
    ):
        raise HookFailure("malformed")
    return value


def encode(message: Mapping[str, object], limit: int) -> bytes:
    """One line for the hook; refuses what JSON cannot carry and anything over `limit`."""
    try:
        text = json.dumps(
            {"protocol": PROTOCOL, **message}, allow_nan=False, separators=(",", ":")
        )
    except (TypeError, ValueError, RecursionError):
        raise HookFailure("unencodable") from None
    data = text.encode() + b"\n"
    if len(data) > limit:
        raise Oversize()
    return data


def start(call: OperationCall) -> Message:
    """The call as the hook sees it. No scope, lease or credential crosses."""
    return {
        "type": "start",
        "call": {
            "operation": call.operation,
            "inputs": dict(call.inputs),
            "actor": call.actor.subject,
            "key": call.key,
            "phase": call.phase,
        },
    }


def outcome_out(outcome: OperationOutcome) -> Message:
    return {
        "status": outcome.status,
        "invocation": outcome.invocation,
        "result": dict(outcome.result),
        "code": outcome.code,
    }


def outcome_in(value: object, invocation: str) -> OperationOutcome:
    """The hook's outcome; `invocation` is used when the hook names none."""
    if not isinstance(value, dict) or not set(value) <= OUTCOME_FIELDS:
        raise HookFailure("invalid_outcome")
    status = value.get("status")
    named = value.get("invocation", invocation)
    result = value.get("result", {})
    code = value.get("code")
    if (
        status not in STATUSES
        or not isinstance(status, str)
        or not isinstance(named, str)
        or not isinstance(result, dict)
        or not (code is None or isinstance(code, str))
    ):
        raise HookFailure("invalid_outcome")
    return OperationOutcome(status, named, result, code)


def shape(message: Message, fields: frozenset[str]) -> None:
    if set(message) != fields | {"protocol", "type"}:
        raise HookFailure("malformed")
