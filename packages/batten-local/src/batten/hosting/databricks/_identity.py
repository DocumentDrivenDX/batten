"""The Databricks provider of `batten.identity/1`: forwarded-user headers, and the person's own
token for governed data.

Databricks Apps forwards the signed-in person in `x-forwarded-email` and `x-forwarded-user`
and their access token in `x-forwarded-access-token`. The token is held for the duration of
one request, in a context variable, and handed out only to that person's own call."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from batten.contracts import Actor
from starlette.requests import Request

from ._deployment import IDENTITY, Deployment

INTERFACE = {"id": "batten.identity", "version": "1"}
TOKEN_HEADER = "x-forwarded-access-token"


class DatabricksIdentity:
    """Provider `databricks.apps.forwarded-user` of `batten.identity/1`."""

    provider = IDENTITY

    def __init__(self, deployment: Deployment):
        self.people = deployment.identities
        self._held: ContextVar[tuple[Actor, str] | None] = ContextVar(
            "batten_forwarded_token", default=None
        )

    def resolve(self, request: Request) -> Actor | None:
        emails = request.headers.getlist("x-forwarded-email")
        subjects = request.headers.getlist("x-forwarded-user")
        if len(emails) != 1 or len(subjects) != 1:
            return None
        user = f"user:{emails[0]}"
        entry = self.people.get(user)
        if entry is None or subjects[0] != entry["id"]:
            return None
        return Actor(user, session=subjects[0])

    async def check(self, actor: Actor, operation: str) -> bool:
        entry = self.people.get(actor.subject)
        return (
            entry is not None
            and actor.session == entry["id"]
            and actor.kind == "person"
        )

    @contextmanager
    def bind(self, actor: Actor, request: Request) -> Generator[None]:
        """Hold this request's token for `actor` until the request ends. No token, no hold."""
        tokens = request.headers.getlist(TOKEN_HEADER)
        marker = self._held.set((actor, tokens[0]) if len(tokens) == 1 else None)
        try:
            yield
        finally:
            self._held.reset(marker)

    @property
    def credentials(self) -> ForwardedCredentials:
        return ForwardedCredentials(self._held)


class ForwardedCredentials:
    """`batten.governed.Credentials`: the signed-in person's own token, for that person only.

    A service identity, a batch actor and anyone other than the person whose request is in
    flight get nothing, so governed data is refused rather than run on borrowed authority."""

    def __init__(self, held: ContextVar[tuple[Actor, str] | None]) -> None:
        self._held = held

    async def credential(self, actor: Actor) -> str | None:
        held = self._held.get()
        if actor.kind != "person" or held is None or held[0] != actor:
            return None
        return held[1]


__all__ = ["DatabricksIdentity", "ForwardedCredentials"]
