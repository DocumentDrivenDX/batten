"""Request parsing and public operation endpoints."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import cast

from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.runtime import Host
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from ._ports import LocalSessions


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


class Routes:
    def __init__(
        self,
        host: Host,
        sessions: LocalSessions,
        assets: Path,
        max_body_bytes: int,
        api_digest: str | None,
    ):
        self.host, self.sessions, self.assets, self.max_body_bytes = (
            host,
            sessions,
            assets,
            max_body_bytes,
        )

        self.api_digest = api_digest

    @asynccontextmanager
    async def lifetime(self, app: Starlette) -> AsyncGenerator[None, None]:
        async with self.host:
            if not await self.host.admit(self.host.config.artifact):
                raise RuntimeError("app admission refused")
            yield

    async def index(self, request: Request) -> Response:
        return FileResponse(self.assets / "index.html")

    async def session(self, request: Request) -> Response:
        actor = self.sessions.resolve(request.cookies.get("batten_local"))
        return JSONResponse({
            "actor": dict(self.sessions.profile(actor)) if actor else None
        })

    async def login(self, request: Request) -> Response:
        value = await body(request, self.max_body_bytes)
        if set(value) != {"actor"} or not isinstance(value["actor"], str):
            return JSONResponse({"code": "invalid"}, status_code=400)
        self.sessions.logout(request.cookies.get("batten_local"))
        cookie = self.sessions.login(value["actor"])
        if cookie is None:
            return JSONResponse({"code": "denied"}, status_code=403)
        response = JSONResponse({"status": "succeeded"})
        response.set_cookie(
            "batten_local",
            cookie,
            httponly=True,
            samesite="strict",
            path=str(request.scope.get("root_path", "")) + "/api",
        )
        return response

    async def logout(self, request: Request) -> Response:
        self.sessions.logout(request.cookies.get("batten_local"))
        response = JSONResponse({"status": "succeeded"})
        response.delete_cookie(
            "batten_local", path=str(request.scope.get("root_path", "")) + "/api"
        )
        return response

    async def invoke(self, request: Request) -> Response:
        actor = self.sessions.resolve(request.cookies.get("batten_local"))
        if actor is None:
            return JSONResponse({"status": "denied", "code": "denied"}, status_code=403)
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
            "precondition_failed": 409,
            "unavailable": 503,
            "uncertain": 202,
        }
        return JSONResponse(asdict(outcome), status_code=codes.get(outcome.status, 200))

    async def _dispatch(self, call: OperationCall) -> OperationOutcome:
        if self.api_digest is None:
            return await self.host.invoke(call)
        try:
            scope = await self.host.open_scope(
                call.actor, uuid.uuid4().hex, api_digest=self.api_digest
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
    if (
        not isinstance(inputs, dict)
        or value.keys() - {"inputs", "key", "phase", "confirmation"}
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
    )
