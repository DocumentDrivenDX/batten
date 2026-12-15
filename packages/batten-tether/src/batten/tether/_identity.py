"""The host identity a Tether actor carries.

Tether copies its `Actor` with the credential object intact, so the batten actor the host's
gate resolved travels with every policy request, model request and tool context. Nothing
the model or the browser sends can build one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from batten.contracts import Actor as HostActor

from tether.client import Actor

Token = Callable[[], Awaitable[str | None]]


class HostCredential:
    """A Tether `Credential` holding the host's actor and, for `caller` aliases, a source of
    the person's own token. `authorization` is the header's value, as Tether's adapters send it
    (`Bearer <token>`), so the source gives the bare token. Never serialized: Tether excludes
    credentials."""

    __slots__ = ("actor", "roles", "_token")

    def __init__(
        self,
        actor: HostActor,
        *,
        roles: frozenset[str] = frozenset(),
        token: Token | None = None,
    ) -> None:
        self.actor, self.roles, self._token = actor, roles, token

    async def authorization(self) -> str | None:
        token = None if self._token is None else await self._token()
        return f"Bearer {token}" if token else None

    def __repr__(self) -> str:
        return "HostCredential()"


def tether_actor(
    actor: HostActor, *, roles: frozenset[str] = frozenset(), token: Token | None = None
) -> Actor:
    """The Tether actor for a host actor: the subject is the session owner."""
    return Actor(
        id=actor.subject,
        kind=actor.kind,
        principal=actor.subject,
        credential=HostCredential(actor, roles=roles, token=token),
    )


def host_credential(actor: Actor | None) -> HostCredential | None:
    """The host credential of a Tether actor, or None when it carries none or another
    subject's (a forged or copied actor never passes)."""
    credential = getattr(actor, "credential", None) if actor is not None else None
    if not isinstance(credential, HostCredential) or actor is None:
        return None
    return credential if credential.actor.subject == actor.id else None
