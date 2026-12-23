"""Shared, authenticated HTTP operation transport."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, replace
from typing import cast

from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.runtime import Host
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


async def body(request: Request, maximum: int) -> dict[str, object]:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise ValueError("JSON required")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > maximum:
            raise ValueError("request too large")
        chunks.extend(chunk)
    value: object = json.loads(chunks)
    if not isinstance(value, dict):
        raise ValueError("object required")
    return cast(dict[str, object], value)


class OperationIngress:
    """Dispatch operation HTTP requests for a principal verified by the host."""

    def __init__(
        self,
        host: Host,
        max_body_bytes: int,
        *,
        api_digest: str | None = None,
        scoped: bool = False,
    ):
        if max_body_bytes < 1:
            raise ValueError("explicit request bound required")
        if api_digest is not None and not re.fullmatch(r"[a-f0-9]{64}", api_digest):
            raise ValueError("prepared API digest must be a SHA-256 digest")
        self.host, self.max_body_bytes, self.api_digest = (
            host,
            max_body_bytes,
            api_digest,
        )
        self.scoped = scoped

    async def invoke(self, request: Request, actor: Actor) -> Response:
        if self.api_digest is not None and request.headers.getlist("x-lintel-api") != [
            self.api_digest
        ]:
            return JSONResponse({"status": "precondition_failed"}, status_code=412)
        try:
            call = _operation_call(
                request.path_params["operation"],
                actor,
                await body(request, self.max_body_bytes),
            )
        except ValueError:
            return JSONResponse({"status": "invalid"}, status_code=400)
        outcome = await self._dispatch(call)
        codes = {
            "denied": 403,
            "invalid": 400,
            "not_found": 404,
            "precondition_failed": 409,
            "unavailable": 503,
            "uncertain": 202,
        }
        return JSONResponse(asdict(outcome), status_code=codes.get(outcome.status, 200))

    async def _dispatch(self, call: OperationCall) -> OperationOutcome:
        if self.api_digest is None:
            return await (
                self.host.invoke_scoped(call) if self.scoped else self.host.invoke(call)
            )
        try:
            scope = await self.host.open_scope(
                call.actor,
                uuid.uuid4().hex,
                api_digest=self.api_digest,
                operation=call.operation,
            )
        except (RuntimeError, ValueError):
            return OperationOutcome(
                "unavailable", call.key or "", {}, "scope_unavailable"
            )
        try:
            return await self.host.invoke(replace(call, scope=scope))
        finally:
            await self.host.close_scope(scope)


def _operation_call(
    operation: str, actor: Actor, value: dict[str, object]
) -> OperationCall:
    inputs = value.get("inputs")
    key = value.get("key")
    phase = value.get("phase", "invoke")
    confirmation = value.get("confirmation")
    issued_at = value.get("issued_at")
    cursor = value.get("cursor")
    presence = value.get("presence")
    if (
        not isinstance(inputs, dict)
        or value.keys()
        - {"inputs", "key", "phase", "confirmation", "issued_at", "cursor", "presence"}
        or not (presence is None or isinstance(presence, dict))
        or not (issued_at is None or isinstance(issued_at, str))
        or not (cursor is None or isinstance(cursor, str))
        or (key is not None and not isinstance(key, str))
        or not isinstance(phase, str)
        or phase not in {"invoke", "observe"}
        or (
            "confirmation" in value
            and (not isinstance(confirmation, str) or not confirmation)
        )
        or (phase == "observe" and confirmation is not None)
    ):
        raise ValueError("invalid operation call")
    return OperationCall(
        operation,
        inputs,
        actor,
        key,
        phase,
        confirmation=cast(str | None, confirmation),
        issued_at=issued_at,
        cursor=cursor,
        presence=cast(dict[str, object] | None, presence),
    )
