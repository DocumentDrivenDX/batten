"""The operation routes every deployed host serves, behind the request gate."""

from __future__ import annotations

from dataclasses import asdict
from typing import cast

from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.runtime import Host
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ._envelope import read_call
from .identity import DatabricksPersonIdentities

STATUSES = {
    "denied": 403,
    "invalid": 400,
    "precondition_failed": 409,
    "not_found": 404,
    "unavailable": 503,
    "uncertain": 202,
}


async def call_in_scope(
    host: Host, call: OperationCall, scoped: bool
) -> OperationOutcome:
    """Hooks run only inside a live scope, so a deployment that has them opens one for the
    signed-in person around the call; others call the host as they always have."""
    return await (host.invoke_scoped(call) if scoped else host.invoke(call))


async def operation_reply(host: Host, request: Request, scoped: bool) -> Response:
    """Invoke the operation a signed-in person's request names."""
    result = await call_in_scope(host, await read_call(request), scoped)
    return JSONResponse(asdict(result), status_code=STATUSES.get(result.status, 200))


def credentials_reply(
    identities: DatabricksPersonIdentities, request: Request, purposes: frozenset[str]
) -> Response:
    """What the host uses this person's token for, and whether the token has the scope."""
    actor = cast(Actor, request.state.actor)
    return JSONResponse({"purposes": identities.credentials.scopes(actor, purposes)})


def session_reply(identities: DatabricksPersonIdentities, request: Request) -> Response:
    actor = cast(Actor, request.state.actor)
    return JSONResponse({"actor": identities.effective_people[actor.subject]})
