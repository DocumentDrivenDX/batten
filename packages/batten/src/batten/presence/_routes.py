"""Browser routes for step-up, enrollment and challenges (CONTRACT-037 rule 9)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import cast

from batten.contracts import Actor, Operation
from batten.presence._presence import Presence
from batten.presence._values import PresenceRefused
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

MAX_BODY_BYTES = 65_536
DENIED = {"code": "denied"}


async def _body(request: Request) -> dict[str, object]:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise ValueError("JSON required")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_BODY_BYTES:
            raise ValueError("request too large")
        chunks.extend(chunk)
    value: object = json.loads(chunks)
    if not isinstance(value, dict):
        raise ValueError("object required")
    return cast(dict[str, object], value)


def _text(value: dict[str, object], name: str) -> str:
    found = value.get(name)
    if not isinstance(found, str) or not found or len(found) > 1024:
        raise ValueError(f"{name} required")
    return found


def _object(value: dict[str, object], name: str) -> dict[str, object]:
    found = value.get(name)
    if not isinstance(found, dict):
        raise ValueError(f"{name} required")
    return cast(dict[str, object], found)


Step = Callable[[Actor, dict[str, object]], Awaitable[Mapping[str, object]]]


def _route(path: str, step: Step, actor_of: Callable[[Request], Actor | None]) -> Route:
    async def endpoint(request: Request) -> Response:
        actor = actor_of(request)
        if actor is None or request.headers.getlist("authorization"):
            return JSONResponse(DENIED, status_code=403)
        try:
            return JSONResponse(dict(await step(actor, await _body(request))))
        except PresenceRefused:
            return JSONResponse(DENIED, status_code=403)
        except (ValueError, KeyError, TypeError):
            return JSONResponse({"code": "invalid"}, status_code=400)

    return Route(f"/api/presence/{path}", endpoint, methods=["POST"])


def presence_routes(
    presence: Presence,
    actor_of: Callable[[Request], Actor | None],
    operations: Mapping[str, Operation],
) -> tuple[BaseRoute, ...]:
    """The routes, to mount under `/api/presence/` of a browser ingress. `actor_of` gives
    the signed-in person of a request. A request with an `Authorization` header is refused:
    enrollment is for a browser session, never a token."""

    async def step_up(actor: Actor, value: dict[str, object]) -> Mapping[str, object]:
        return {"ticket": await presence.start_step_up(actor)}

    async def finish(actor: Actor, value: dict[str, object]) -> Mapping[str, object]:
        grant = await presence.finish_step_up(
            actor, _text(value, "ticket"), _text(value, "proof")
        )
        return {"grant": grant}

    async def options(actor: Actor, value: dict[str, object]) -> Mapping[str, object]:
        return await presence.registration_options(actor, _text(value, "grant"))

    async def register(actor: Actor, value: dict[str, object]) -> Mapping[str, object]:
        identifier = await presence.register(
            actor, _text(value, "grant"), _object(value, "credential")
        )
        return {"credential_id": identifier}

    async def challenge(actor: Actor, value: dict[str, object]) -> Mapping[str, object]:
        operation = operations.get(_text(value, "operation"))
        if operation is None or not operation.person_only:
            raise PresenceRefused("not_person_only")
        return await presence.challenge(actor, operation.id, _object(value, "inputs"))

    steps = {
        "step-up": step_up,
        "step-up/finish": finish,
        "registration-options": options,
        "register": register,
        "challenge": challenge,
    }
    return tuple(_route(path, step, actor_of) for path, step in steps.items())
