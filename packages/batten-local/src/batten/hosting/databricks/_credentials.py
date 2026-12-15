"""The signed-in person's own token: how long the host holds it, and what it is used for."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import time
from collections.abc import Awaitable, Callable, Generator, Iterable
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from typing import cast

from batten.contracts import Actor

CEILING_SECONDS = 900.0
EXPIRY_MARGIN_SECONDS = 30.0
SCOPES = {"governed": "sql", "files": "files", "model": "model-serving"}
"""The user API scope an App must declare before a person's token works for each purpose."""

GRANTED, MISSING, UNKNOWN = "granted", "missing", "unknown"


@dataclass(frozen=True)
class Claims:
    """What a token says about itself, read without verifying it. Databricks documents neither
    claim, so `expires` only ever shortens a hold and `scopes` is only ever reported; None
    means the token does not say."""

    expires: float | None = None
    scopes: frozenset[str] | None = None


def read_claims(token: str) -> Claims:
    """The claims of a JWT; nothing known about anything else."""
    parts = token.split(".")
    if len(parts) != 3:
        return Claims()
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        body = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, RecursionError):
        return Claims()
    if not isinstance(body, dict):
        return Claims()
    expires = body.get("exp")
    known = type(expires) in {int, float} and math.isfinite(cast(float, expires))
    return Claims(
        float(cast(float, expires)) if known else None,
        _scopes(body.get("scope", body.get("scp"))),
    )


def _scopes(value: object) -> frozenset[str] | None:
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return frozenset(cast(list[str], value))
    return None


def covers(scopes: frozenset[str] | None, needed: str) -> str:
    """Whether a token's scopes include `needed` or a narrower form of it (`sql:read`)."""
    if scopes is None:
        return UNKNOWN
    if "all-apis" in scopes or any(
        s == needed or s.startswith((f"{needed}:", f"{needed}.")) for s in scopes
    ):
        return GRANTED
    return MISSING


class _Hold:
    """One request's token, or one turn's. Ending it empties it, so a task that outlives the
    request and still has the request's context finds nothing."""

    __slots__ = ("actor", "clock", "ends", "scopes", "token")

    def __init__(
        self,
        actor: Actor,
        token: str,
        ends: float,
        scopes: frozenset[str] | None,
        clock: Callable[[], float],
    ) -> None:
        self.actor, self.scopes, self.clock = actor, scopes, clock
        self.ends = ends
        self.token: str | None = token

    def end(self) -> None:
        self.token = None

    def __repr__(self) -> str:
        return "_Hold()"


def _nothing() -> None:
    return None


_HELD: ContextVar[_Hold | None] = ContextVar("batten_forwarded_token", default=None)


class TokenVault:
    """Holds the signed-in person's token for one request, for that person only.

    The hold lives in the request's context, whichever vault made it, so concurrent requests,
    including two from the same person, never see each other's token. It ends at the earliest
    of: the end of the response, 30 seconds before the token says it expires, and
    `ceiling_seconds`. An agent turn the request starts has a hold of its own past the
    response (`lend`), within the other two bounds. The token is never placed on an `Actor`, an operation
    input, an audit frame or a log line, and the repr shows nothing."""

    def __init__(
        self,
        ceiling_seconds: float = CEILING_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        if not 0 < ceiling_seconds < math.inf:
            raise ValueError("invalid token ceiling")
        self._ceiling, self._clock, self._wall = ceiling_seconds, clock, wall

    @contextmanager
    def hold(self, actor: Actor, token: str | None) -> Generator[Callable[[], None]]:
        """Hold `token` for `actor` until the block ends, or until the yielded function is
        called. No token, no hold."""
        held = None if token is None else self._new(actor, token)
        end = _nothing if held is None else held.end
        marker = _HELD.set(held)
        try:
            yield end
        finally:
            end()
            _HELD.reset(marker)

    @contextmanager
    def lend(self) -> Generator[Callable[[], None]]:
        """For the agent turn started inside the block, which runs after the response in a copy
        of this context: a hold of its own on the request's token. Anything else the request
        started keeps the request's hold and loses the token with it. The turn's hold ends when
        the yielded function is called or the block fails, and never later than the request's
        own could have: the token's expiry and the ceiling still count from the request."""
        held = _HELD.get()
        if held is None or held.token is None:
            yield _nothing
            return
        turn = _Hold(held.actor, held.token, held.ends, held.scopes, held.clock)
        timer = asyncio.get_running_loop().call_later(
            max(0.0, turn.ends - turn.clock()), turn.end, context=Context()
        )

        def give_back() -> None:
            timer.cancel()
            turn.end()

        marker = _HELD.set(turn)
        try:
            yield give_back
        except BaseException:
            give_back()
            raise
        finally:
            _HELD.reset(marker)

    def _new(self, actor: Actor, token: str) -> _Hold:
        claims, lasts = read_claims(token), self._ceiling
        if claims.expires is not None:
            left = claims.expires - self._wall() - EXPIRY_MARGIN_SECONDS
            lasts = min(lasts, left)
        return _Hold(actor, token, self._clock() + lasts, claims.scopes, self._clock)

    def _live(self, actor: Actor) -> _Hold | None:
        """The hold, for the person it is for. An actor that names no session, as a storage
        call's does, is matched by its subject."""
        held = _HELD.get()
        if (
            held is None
            or actor.kind != "person"
            or held.actor.subject != actor.subject
            or actor.session not in {None, held.actor.session}
            or held.clock() >= held.ends
        ):
            return None
        return held

    def token_for(self, actor: Actor) -> str | None:
        held = self._live(actor)
        return None if held is None else held.token

    def scopes_for(self, actor: Actor) -> frozenset[str] | None:
        held = self._live(actor)
        return None if held is None else held.scopes

    def __repr__(self) -> str:
        return "TokenVault()"


class ForwardedCredentials:
    """`batten.governed.Credentials`: the person's own token from the vault.

    A batch actor, a service identity and anyone other than the person whose request is in
    flight get nothing, so a call is refused rather than run on borrowed authority.

    The host makes the hold. An operator's binding that needs the person's token, such as a
    files or an ontology binding, takes `ForwardedCredentials()` and reads the same one."""

    def __init__(self, vault: TokenVault | None = None) -> None:
        self._vault = vault or TokenVault()

    async def credential(self, actor: Actor) -> str | None:
        return self._vault.token_for(actor)

    def source(self, actor: Actor) -> Callable[[], Awaitable[str | None]]:
        """The person's token as a model call takes it (`batten.tether.tether_actor`): asked
        for when the call is made, so it is None once the request has ended."""

        async def token() -> str | None:
            return self._vault.token_for(actor)

        return token

    def scopes(
        self, actor: Actor, purposes: Iterable[str]
    ) -> dict[str, dict[str, str]]:
        """For each purpose, the scope the App must declare and whether this person's token has
        it: `granted`, `missing`, or `unknown` when the token does not say."""
        held = self._vault.scopes_for(actor)
        return {
            purpose: {
                "scope": SCOPES[purpose],
                "status": covers(held, SCOPES[purpose]),
            }
            for purpose in sorted(purposes)
        }

    def __repr__(self) -> str:
        return "ForwardedCredentials()"
