from __future__ import annotations

from collections.abc import Sequence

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


def is_forwarded_header(name: bytes) -> bool:
    return name.lower().startswith(b"x-forwarded-")


def apps_private_header(name: bytes) -> bool:
    return name.lower() == TOKEN_HEADER.encode()


class AppsHeaders:
    sign_in: str | None = None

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
