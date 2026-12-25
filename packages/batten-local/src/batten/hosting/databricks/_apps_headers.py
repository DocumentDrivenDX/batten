from __future__ import annotations

import hmac
from collections.abc import Mapping, Sequence

from batten.contracts import Actor
from batten.hosting.sources import SignedIn
from starlette.requests import Request
from starlette.routing import BaseRoute

ISSUER = "databricks.apps"
MAX_HEADER_BYTES = 256
MAX_TOKEN_BYTES = 8192
TOKEN_HEADER = "x-forwarded-access-token"


def clean(value: str, limit: int = MAX_HEADER_BYTES) -> bool:
    return (
        0 < len(value.encode()) <= limit and value.isprintable() and "\n" not in value
    )


def forwarded_host(request: Request) -> Sequence[str]:
    return request.headers.getlist("x-forwarded-host")


def apps_token(request: Request) -> str | None:
    tokens = request.headers.getlist(TOKEN_HEADER)
    return tokens[0] if len(tokens) == 1 and clean(tokens[0], MAX_TOKEN_BYTES) else None


class AppsHeaders:
    sign_in = None

    async def identify(self, request: Request) -> SignedIn | str:
        emails = request.headers.getlist("x-forwarded-email")
        subjects = request.headers.getlist("x-forwarded-user")
        if not emails and not subjects:
            return "absent"
        if len(emails) != 1 or len(subjects) != 1:
            return "ambiguous"
        if not clean(emails[0]) or not clean(subjects[0]):
            return "malformed"
        return SignedIn(ISSUER, subjects[0], subjects[0], None, emails[0])

    async def still_signed_in(self, session: str) -> bool:
        return True

    def routes(self) -> Sequence[BaseRoute]:
        return ()

    def ready(self) -> bool:
        return True


def rostered(
    people: Mapping[str, Mapping[str, object]], found: SignedIn
) -> Actor | str:
    user = f"user:{found.email}"
    entry = people.get(user)
    if entry is None:
        return "unknown"
    if not hmac.compare_digest(found.subject.encode(), str(entry["id"]).encode()):
        return "mismatch"
    return Actor(user, session=found.session)
