"""The request gate: who may reach the app, and the token held for the request."""

from __future__ import annotations

from collections.abc import Mapping

from batten.asgi import IngressDenials
from batten.contracts import Actor, Observations, correlated
from starlette.applications import Starlette
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .identity import TOKEN_HEADER, UNVERIFIED, DatabricksPersonIdentities


class RequestGate:
    """Admits a forwarded person, or refuses with one uniform 403.

    The reason class (`absent`, `ambiguous`, `malformed`, `unknown`, `mismatch`, `host`,
    `origin`, `unverified`) goes to the audit log as `identity:refused`; the response never
    says why, and neither the log nor the response carries a header value or the token. Each
    reason is recorded at most ten times a minute, so a stranger cannot fill the record."""

    def __init__(
        self,
        identities: DatabricksPersonIdentities,
        hostname: str,
        origin: str,
        app: Starlette,
        headers: Mapping[str, str],
    ) -> None:
        self._identities, self._hostname, self._origin = identities, hostname, origin
        self._app, self._headers = app, headers
        self._denials: tuple[Observations, IngressDenials] | None = None

    async def refuse(self, reason: str) -> Response:
        log = getattr(self._app.state, "log", None)
        if log is not None:
            if self._denials is None or self._denials[0] is not log:
                self._denials = (log, IngressDenials(log))
            await self._denials[1].refuse(reason)
        return JSONResponse({"status": "denied", "code": "denied"}, status_code=403)

    async def refusal(self, request: Request) -> tuple[Actor | None, str | None]:
        found = self._identities.identify(request)
        if not isinstance(found, Actor):
            return None, found
        if request.headers.getlist("x-forwarded-host") != [self._hostname]:
            return None, "host"
        if request.method not in {"GET", "HEAD"} and request.headers.getlist(
            "origin"
        ) != [self._origin]:
            return None, "origin"
        if not await self._identities.verified(
            found, self._identities.token_of(request)
        ):
            return None, UNVERIFIED
        return found, None

    async def __call__(
        self, request: Request, next_response: RequestResponseEndpoint
    ) -> Response:
        actor, reason = await self.refusal(request)
        if actor is None:
            response = await self.refuse(reason or "unknown")
        else:
            request.state.actor = actor
            token = self._identities.token_of(request)
            # Handlers and logs below this point never see the token header.
            request.scope["headers"] = [
                (name, value)
                for name, value in request.scope["headers"]
                if name.lower() != TOKEN_HEADER.encode()
            ]
            try:
                with (
                    correlated(request.headers.getlist("traceparent")),
                    self._identities.vault.hold(actor, token),
                ):
                    response = await next_response(request)
            except (ValueError, RecursionError):
                response = JSONResponse({"status": "invalid"}, status_code=400)
        response.headers.update(self._headers)
        return response
