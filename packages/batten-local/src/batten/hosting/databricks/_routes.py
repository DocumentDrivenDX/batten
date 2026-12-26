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
    return await (host.invoke_scoped(call) if scoped else host.invoke(call))


async def operation_reply(host: Host, request: Request, scoped: bool) -> Response:
    result = await call_in_scope(host, await read_call(request), scoped)
    return JSONResponse(asdict(result), status_code=STATUSES.get(result.status, 200))


def credentials_reply(
    identities: DatabricksPersonIdentities, request: Request, purposes: frozenset[str]
) -> Response:
    actor = cast(Actor, request.state.actor)
    return JSONResponse({"purposes": identities.credentials.scopes(actor, purposes)})


SESSION_FIELDS = ("id", "name", "email", "roles", "attributes")


def session_reply(identities: DatabricksPersonIdentities, request: Request) -> Response:
    actor = cast(Actor, request.state.actor)
    entry = identities.effective_people[actor.subject]
    return JSONResponse({"actor": {k: entry[k] for k in SESSION_FIELDS if k in entry}})
