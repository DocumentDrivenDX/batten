"""The person the Databricks Apps proxy forwards, resolved against the roster."""

from __future__ import annotations

import hmac
from collections.abc import Mapping

from batten.contracts import Actor
from starlette.requests import Request

MAX_HEADER_BYTES = 256
MAX_TOKEN_BYTES = 8192


def clean(value: str, limit: int = MAX_HEADER_BYTES) -> bool:
    return (
        0 < len(value.encode()) <= limit and value.isprintable() and "\n" not in value
    )


class ForwardedPeople:
    """Resolves the forwarded person against the roster, and says why when it cannot."""

    def __init__(self, people: Mapping[str, Mapping[str, object]]) -> None:
        self.people = people

    def identify(self, request: Request) -> Actor | str:
        """The actor, or the reason class for refusing: `absent`, `ambiguous`, `malformed`,
        `unknown` or `mismatch`. The reason never carries a header value."""
        emails = request.headers.getlist("x-forwarded-email")
        subjects = request.headers.getlist("x-forwarded-user")
        if not emails and not subjects:
            return "absent"
        if len(emails) != 1 or len(subjects) != 1:
            return "ambiguous"
        if not clean(emails[0]) or not clean(subjects[0]):
            return "malformed"
        user = f"user:{emails[0]}"
        entry = self.people.get(user)
        if entry is None:
            return "unknown"
        if not hmac.compare_digest(subjects[0].encode(), str(entry["id"]).encode()):
            return "mismatch"
        return Actor(user, session=subjects[0])

    def resolve(self, request: Request) -> Actor | None:
        found = self.identify(request)
        return found if isinstance(found, Actor) else None
