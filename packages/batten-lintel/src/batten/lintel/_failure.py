"""Whitelist safe host errors without echoing provider diagnostics."""

import sys
from typing import cast

from lintel.ports import ExecutionError, ExecutionErrorCode


def failure(status: str, code: str | None) -> ExecutionError:
    """The host's status is the meaning; its code only picks a name within it."""
    aliases = {
        "not_admitted": "API_MISMATCH",
        "deadline_exceeded": "LIMIT_EXCEEDED",
        "limit_exceeded": "LIMIT_EXCEEDED",
        "invalid_selection": "INVALID",
        "unsupported_selection": "UNSUPPORTED",
        "invalid_key": "INVALID",
    }
    public = aliases.get(code or "", (code or "").upper())
    named = status in {"denied", "invalid", "precondition_failed"}
    meaning = cast(ExecutionErrorCode, status.upper() if named else "BUSY")
    only = {"denied": "API_MISMATCH", "unavailable": "LIMIT_EXCEEDED"}
    if public != only.get(status, public):
        public = meaning
    try:
        return ExecutionError(cast(ExecutionErrorCode, public))
    except ValueError:
        return ExecutionError(meaning)


def native_failure(error: BaseException) -> ExecutionError:
    """Consume only the public nominal native error class and its fixed code."""
    kind: object = getattr(
        sys.modules.get("umf_access.unified"), "GeneratedNativeError", None
    )
    current: BaseException | None = error
    for _ in range(8):
        if current is None:
            break
        if isinstance(kind, type) and type(current) is kind:
            code: object = getattr(current, "code", None)
            if type(code) is str and code in {
                "DENIED",
                "INVALID",
                "UNSUPPORTED",
                "LIMIT_EXCEEDED",
                "SCHEMA_MISMATCH",
                "PRECONDITION_FAILED",
                "BUSY",
            }:
                public = "API_MISMATCH" if code == "SCHEMA_MISMATCH" else code
                return ExecutionError(cast(ExecutionErrorCode, public))
        if isinstance(current, TimeoutError):
            return ExecutionError("LIMIT_EXCEEDED")
        current = current.__cause__
    return ExecutionError("BUSY")
