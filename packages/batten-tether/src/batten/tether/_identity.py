"""The host identity a Tether actor carries; nothing the model or browser sends can build one."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from batten.contracts import Actor as HostActor

from tether.client import Actor

Token = Callable[[], Awaitable[str | None]]


class HostCredential:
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
    return Actor(
        id=actor.subject,
        kind=actor.kind,
        principal=actor.subject,
        credential=HostCredential(actor, roles=roles, token=token),
    )


def host_credential(actor: Actor | None) -> HostCredential | None:
    credential = getattr(actor, "credential", None) if actor is not None else None
    if not isinstance(credential, HostCredential) or actor is None:
        return None
    return credential if credential.actor.subject == actor.id else None
