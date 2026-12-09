"""The JSON envelope of an operation request."""

from __future__ import annotations

from typing import cast

from batten.contracts import Actor, OperationCall
from batten.hosting.local.artifacts import parse_json
from starlette.requests import Request


async def read_call(request: Request) -> OperationCall:
    """The operation call in a signed-in person's request body; anything else raises."""
    actor = cast(Actor, request.state.actor)
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise ValueError("JSON required")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16_384:
            raise ValueError("operation body exceeds limit")
        raw.extend(chunk)
    decoded = parse_json(raw.decode())
    if not isinstance(decoded, dict):
        raise ValueError("operation body must be an object")
    value = cast(dict[str, object], decoded)
    inputs, key, phase = (
        value.get("inputs"),
        value.get("key"),
        value.get("phase", "invoke"),
    )
    issued_at, cursor = value.get("issued_at"), value.get("cursor")
    if (
        not set(value) <= {"inputs", "key", "phase", "issued_at", "cursor"}
        or not isinstance(inputs, dict)
        or not all(v is None or isinstance(v, str) for v in (issued_at, cursor))
        or (key is not None and not isinstance(key, str))
        or not isinstance(phase, str)
        or phase not in ("invoke", "observe")
    ):
        raise ValueError("invalid operation envelope")
    call = OperationCall(
        request.path_params["operation"],
        cast(dict[str, object], inputs),
        actor,
        key,
        phase,
        issued_at=cast("str | None", issued_at),
        cursor=cast("str | None", cursor),
    )
    return call
