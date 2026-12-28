"""A minimal approval app for the permission ledger (CONTRACT-027).

An approver signs in through the host's identity (`identify` returns a subject or None), holds
roles from an operator-approved table (`RoleSource`), and decides pending requests or revokes
grants. Rules (no self-approval, role by risk class, two approvers for a credential, narrowing
conditions, stale versions) are the `Ledger`'s; the app adds identity, origin and body checks,
and maps refusals to responses. The client never supplies a subject or a role."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Protocol, cast

from batten.contracts import Actor, Observations
from batten.permissions import (
    Approver,
    Ledger,
    Listed,
    Pending,
    PermissionsError,
    fold_principal,
)
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.types import Lifespan

from ._approval_page import PAGE, SCRIPT

Identify = Callable[[Request], Awaitable[str | None]]
MAX_BODY = 16_384
HEADERS = {
    "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
}
STATUS = {
    "approval_self": 403,
    "approval_insufficient": 403,
    "approval_conflict": 409,
    "invalid_request": 400,
    "unknown_request": 404,
    "ledger_unavailable": 503,
}


class RoleSource(Protocol):
    async def roles(self, subject: str) -> frozenset[str] | None: ...


class StaticRoles:
    def __init__(self, table: Mapping[str, Iterable[str]]) -> None:
        self._table: dict[str, frozenset[str]] = {}
        for subject, roles in table.items():
            key = fold_principal(subject)
            self._table[key] = self._table.get(key, frozenset()) | frozenset(roles)

    async def roles(self, subject: str) -> frozenset[str] | None:
        return self._table.get(fold_principal(subject))


def decision_id(request: str, version: int, subject: str, outcome: str) -> str:
    text = json.dumps([request, version, subject, outcome])
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _refusal(code: str, status: int) -> Response:
    return JSONResponse({"status": "refused", "code": code}, status_code=status)


async def _json_body(request: Request) -> dict[str, object]:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise PermissionsError("invalid_request", "json")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY:
            raise PermissionsError("invalid_request", "size")
        raw.extend(chunk)
    try:
        value = json.loads(raw.decode())
    except (ValueError, RecursionError):
        raise PermissionsError("invalid_request", "json") from None
    if not isinstance(value, dict):
        raise PermissionsError("invalid_request", "object")
    return cast(dict[str, object], value)


def _text(body: Mapping[str, object], name: str, default: str | None = None) -> str:
    value = body.get(name, default)
    if not isinstance(value, str):
        raise PermissionsError("invalid_request", name)
    return value


def _pending(item: Pending) -> dict[str, object]:
    r = item.request
    return {
        "id": r.id,
        "application": r.application,
        "revision": r.revision,
        "key": r.key,
        "risk": r.risk,
        "required": r.required,
        "params": r.params,
        "rationale": r.rationale,
        "requested_at": r.requested_at,
        "version": item.version,
        "previous": item.previous,
    }


def _grant(item: Listed) -> dict[str, object]:
    r = item.request
    return {
        "grant": item.grant,
        "request": r.id,
        "application": r.application,
        "key": r.key,
        "risk": r.risk,
        "valid_until": item.valid_until,
        "unenforced": list(item.unenforced),
        "approvals": [
            {"approver": d.approver, "identity": d.identity}
            for d in item.decisions
            if d.outcome == "approve"
        ],
    }


class ApprovalApp:
    def __init__(
        self,
        ledger: Ledger,
        identify: Identify,
        roles: RoleSource,
        origin: str,
        audit: Observations | None,
        identity: str = "headers",
    ) -> None:
        self._ledger, self._identify, self._roles = ledger, identify, roles
        self._identity = identity
        self._origin, self._audit = origin, audit

    async def _record(
        self, subject: str, operation: str, status: str, mutation: bool
    ) -> None:
        if self._audit is None:
            return
        actor = Actor(
            subject, kind="person" if subject != "unauthenticated" else "service"
        )
        try:
            await self._audit.capture(
                actor, operation, uuid.uuid4().hex, status, mutation
            )
        except (OSError, RuntimeError):
            pass

    async def _approver(self, request: Request) -> Approver | None:
        subject = await self._identify(request)
        roles = None if subject is None else await self._roles.roles(subject)
        if subject is None or roles is None:
            await self._record(
                subject or "unauthenticated", "permissions:denied", "unknown", False
            )
            return None
        return Approver(subject, roles, self._identity)

    def handler(
        self,
        operation: str,
        mutation: bool,
        work: Callable[[Request, Approver], Awaitable[Response]],
    ) -> Callable[[Request], Awaitable[Response]]:
        async def handle(request: Request) -> Response:
            approver = await self._approver(request)
            if approver is None:
                response = _refusal("denied", 403)
            elif mutation and request.headers.getlist("origin") != [self._origin]:
                await self._record(
                    approver.subject, "permissions:denied", "origin", False
                )
                response = _refusal("denied", 403)
            else:
                try:
                    response = await work(request, approver)
                    await self._record(approver.subject, operation, "ok", mutation)
                except PermissionsError as error:
                    await self._record(
                        approver.subject, operation, error.code, mutation
                    )
                    response = _refusal(error.code, STATUS.get(error.code, 403))
            response.headers.update(HEADERS)
            return response

        return handle

    async def requests(self, request: Request, approver: Approver) -> Response:
        found = await self._ledger.pending(approver)
        return JSONResponse({"requests": [_pending(p) for p in found]})

    async def grants(self, request: Request, approver: Approver) -> Response:
        found = [i for i in await self._ledger.listing() if i.status == "approved"]
        return JSONResponse({"grants": [_grant(i) for i in found]})

    async def decide(self, request: Request, approver: Approver) -> Response:
        body = await _json_body(request)
        outcome, version = _text(body, "outcome"), body.get("expected_version")
        conditions, expires = body.get("conditions", {}), body.get("expires_at")
        if (
            not set(body)
            <= {"outcome", "expected_version", "conditions", "expires_at", "note"}
            or outcome not in {"approve", "deny"}
            or not isinstance(version, int)
            or isinstance(version, bool)
            or not isinstance(conditions, dict)
            or not (expires is None or isinstance(expires, str))
        ):
            raise PermissionsError("invalid_request", "decision")
        ident = request.path_params["id"]
        status = await self._ledger.decide(
            ident,
            outcome,
            approver,
            decision_id=decision_id(ident, version, approver.subject, outcome),
            expected_version=version,
            conditions=cast(dict[str, object], conditions),
            expires_at=expires,
            note=_text(body, "note", ""),
        )
        return JSONResponse({"status": status})

    async def revoke(self, request: Request, approver: Approver) -> Response:
        body = await _json_body(request)
        if set(body) - {"reason"}:
            raise PermissionsError("invalid_request", "revoke")
        await self._ledger.revoke(
            request.path_params["id"], _text(body, "reason", ""), approver
        )
        return JSONResponse({"status": "revoked"})

    async def verify(self, request: Request, approver: Approver) -> Response:
        return JSONResponse({"verified": await self._ledger.verify()})

    async def page(self, request: Request) -> Response:
        response = HTMLResponse(PAGE)
        response.headers.update(HEADERS)
        return response

    async def script(self, request: Request) -> Response:
        response = Response(SCRIPT, media_type="text/javascript")
        response.headers.update(HEADERS)
        return response


def approval_app(
    ledger: Ledger,
    identify: Identify,
    roles: RoleSource,
    origin: str,
    audit: Observations | None = None,
    *,
    identity: str = "headers",
    lifespan: Lifespan[Starlette] | None = None,
) -> Starlette:
    app = ApprovalApp(ledger, identify, roles, origin, audit, identity)
    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/", app.page),
            Route("/assets/approval.js", app.script),
            Route(
                "/api/requests", app.handler("permissions:list", False, app.requests)
            ),
            Route("/api/grants", app.handler("permissions:list", False, app.grants)),
            Route("/api/verify", app.handler("permissions:verify", False, app.verify)),
            Route(
                "/api/requests/{id}/decide",
                app.handler("permissions:decide", True, app.decide),
                methods=["POST"],
            ),
            Route(
                "/api/grants/{id}/revoke",
                app.handler("permissions:revoke", True, app.revoke),
                methods=["POST"],
            ),
        ],
    )


__all__ = [
    "ApprovalApp",
    "Identify",
    "RoleSource",
    "StaticRoles",
    "approval_app",
    "decision_id",
]
