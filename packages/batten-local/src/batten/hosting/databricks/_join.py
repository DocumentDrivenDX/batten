from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import cast

from batten.contracts import Actor
from batten.hosting.invited import (
    JOIN_PATH,
    PAGE,
    SCRIPT,
    SCRIPT_PATH,
    STATIC,
    read_body,
)
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ._admission import NO_GROUP, NOT_ADDED
from .identity import DatabricksPersonIdentities

OUTSIDE = frozenset({NO_GROUP, NOT_ADDED})
"""The answers that say no door but invitations admits the person. Anything else, an
unverified read included, refuses the join: a member of an admitting group whom the host
could not read would otherwise get a second permanent id (SD-034 5.2 step 2)."""


def _before(
    request: Request,
    found: Actor | str,
    identities: DatabricksPersonIdentities,
    hostname: str,
    origin: str,
) -> str | None:
    if isinstance(found, str):
        return found
    if identities.platform.host_of(request) != [hostname]:
        return "host"
    if request.method in {"GET", "HEAD"}:
        return None
    if request.method != "POST" or request.url.path != JOIN_PATH:
        return "method"
    return None if request.headers.getlist("origin") == [origin] else "origin"


async def join_response(
    request: Request,
    identities: DatabricksPersonIdentities,
    hostname: str,
    origin: str,
    refuse: Callable[[str], Awaitable[Response]],
) -> Response:
    door, found = identities.invited, await identities.identify(request)
    reason = _before(request, found, identities, hostname, origin)
    if reason is not None or door is None or isinstance(found, str):
        return await refuse(reason or "unknown")
    actor = found
    if request.method != "POST":
        script = request.url.path == SCRIPT_PATH
        kind = "text/javascript" if script else "text/html"
        return Response(SCRIPT if script else PAGE, media_type=kind, headers=STATIC)
    body = await read_body(request)
    given = body if isinstance(body, dict) else {}
    token, fields = given.get("token"), given.get("fields", {})
    reason = await door.check(actor, token, fields)
    group = None
    if reason is None:
        group = await identities.refusal(
            actor, identities.platform.token_of(request), invited=False
        )
        reason = None if group in OUTSIDE else group
    if reason is not None:
        return await refuse(reason)
    on_roster = group is None
    if await door.join(actor, cast(str, token), cast(dict, fields), on_roster):
        return JSONResponse(
            {"status": "denied", "code": "denied"}, status_code=403, headers=STATIC
        )
    return JSONResponse({"status": "joined"}, headers=STATIC)
