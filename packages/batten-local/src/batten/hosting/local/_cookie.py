from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from batten.contracts import Actor
from batten.hosting.sources import SignedIn
from starlette.requests import Request
from starlette.routing import BaseRoute

COOKIE = "batten_local"
ISSUER = "batten.local"


class SessionResolver(Protocol):
    def resolve(self, cookie: str | None) -> Actor | None: ...


class CookieSource:
    sign_in: str | None = None

    def __init__(self, identities: SessionResolver) -> None:
        self._identities = identities

    async def identify(self, request: Request) -> SignedIn | str:
        actor = self.actor(request)
        if actor is None or actor.session is None:
            return "no_session"
        return SignedIn(ISSUER, actor.subject, actor.session)

    async def still_signed_in(self, session: str) -> bool:
        return self._identities.resolve(session) is not None

    def routes(self) -> Sequence[BaseRoute]:
        return ()

    def ready(self) -> bool:
        return True

    def actor(self, request: Request) -> Actor | None:
        return self._identities.resolve(request.cookies.get(COOKIE))
