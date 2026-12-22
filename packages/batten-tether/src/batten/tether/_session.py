"""Which session a gate belongs to, and the resources that session was started about.

Tether's policy request names the session only at some gates and carries the held scope only
while a turn runs. The host knows both: it sees every command that starts work in a session, and
it wrote the held scope when it created the session. Tether refuses `held` from every client
(`managed_setting`), so nothing after creation can change it."""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import AsyncIterator, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Literal, cast

from pydantic import JsonValue

from tether.client import (
    Actor,
    Answer,
    AuthzRequest,
    Change,
    ClientProtocol,
    SessionInit,
    SessionStore,
    SessionSummary,
    TurnHandle,
    TurnResult,
)

from ._follow import Reuse, followed, stream_for

Held = dict[str, tuple[str, ...]]
KIND = re.compile(r"[a-z][a-z0-9_]{0,62}")
NAMED = frozenset({"read_session", "read_call_payload", "resume", "link_history"})
"""Tether's actions whose resource is the session itself."""
_current: ContextVar[tuple[str, Reuse | None] | None] = ContextVar(
    "batten_agent_session", default=None
)
"""The session a command works in, and what the turn it starts, or the read of its result, was
allowed."""


@contextmanager
def _within(session_id: str, reuse: Reuse | None = None) -> Generator[None]:
    token = _current.set((session_id, reuse))
    try:
        yield
    finally:
        _current.reset(token)


def session_of(request: AuthzRequest) -> str | None:
    """The session of a policy request; None for a person's own list of sessions."""
    if request.action in NAMED:
        named = request.resource
        return None if named.startswith("owner:") else named
    current = _current.get()
    return None if current is None else current[0]


def reuse_for(request: AuthzRequest) -> Reuse | None:
    """What this gate may reuse: its follower's stream's answers, or those of the turn or the
    read of a turn's result it is asked in, when it is about that turn's own session. Any other
    gate reuses nothing."""
    stream, current = stream_for(request), _current.get()
    if stream is not None:
        return stream
    if current is None or current[0] != session_of(request):
        return None
    return current[1]


class ResultHandle:
    """A turn's handle. Tether asks many read gates for one result, so each call of `result` has
    a `Reuse` of its own, which begins empty and goes with the call. A call that waits for a long
    turn asks again after it, because what it was allowed is then too old."""

    def __init__(self, handle: TurnHandle, session_id: str) -> None:
        self._handle, self._session_id = handle, session_id

    @property
    def turn_id(self) -> str:
        return self._handle.turn_id

    async def result(self) -> TurnResult:
        with _within(self._session_id, Reuse()):
            return await self._handle.result()

    async def cancel(self) -> None:
        await self._handle.cancel()


class SessionClient:
    """A Tether client that says which session its commands work in. Tether runs a turn in a
    copy of the context that started it, so every gate of the turn knows its session, and the
    gates of one turn share one `Reuse`, which begins empty with the command."""

    def __init__(self, client: ClientProtocol) -> None:
        self._client = client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)

    def follow(
        self, *, session_id: str | None = None, since: int | None = None
    ) -> AsyncIterator[Change]:
        return followed(self._client.follow(session_id=session_id, since=since))

    async def send(self, session_id: str, text: str, **given: Any) -> TurnHandle:
        with _within(session_id, Reuse()):
            handle = await self._client.send(session_id, text, **given)
        return ResultHandle(handle, session_id)

    async def confirm(
        self, session_id: str, invocation_id: str, answer: Answer
    ) -> TurnHandle | None:
        with _within(session_id, Reuse()):
            handle = await self._client.confirm(session_id, invocation_id, answer)
        return None if handle is None else ResultHandle(handle, session_id)

    async def resume(self, session_id: str) -> TurnHandle:
        with _within(session_id, Reuse()):
            handle = await self._client.resume(session_id)
        return ResultHandle(handle, session_id)

    async def resolve(
        self,
        session_id: str,
        invocation_id: str,
        outcome: Literal["completed", "not_completed"],
        *,
        reason: str,
    ) -> SessionSummary:
        with _within(session_id):
            return await self._client.resolve(
                session_id, invocation_id, outcome, reason=reason
            )


def checked(held: Mapping[str, Sequence[str]]) -> Held:
    """Resource ids by kind. A session with no scope is an ordinary client's session."""
    if not held:
        raise ValueError("invalid held scope")
    for kind, ids in held.items():
        if (
            KIND.fullmatch(kind) is None
            or isinstance(ids, str)
            or not ids
            or not all(isinstance(i, str) and i for i in ids)
        ):
            raise ValueError("invalid held scope")
    return {kind: tuple(sorted(set(ids))) for kind, ids in held.items()}


class HeldScopes:
    """Reads and writes a session's held scope in Tether's own store. The scope never changes,
    so what was read once is kept (bounded, in memory)."""

    def __init__(self, capacity: int = 4096) -> None:
        self.store: SessionStore | None = None
        self._seen: OrderedDict[tuple[str, str], Held] = OrderedDict()
        self._capacity = capacity

    def _store(self, actor: Actor) -> SessionStore:
        if self.store is None:
            raise RuntimeError("the agent store is not open")
        return self.store.for_actor(actor)

    async def of(self, session_id: str, actor: Actor) -> Held:
        """Empty for a session a client created, and for one the actor does not own, which
        Tether itself then refuses."""
        key = (session_id, actor.id)
        if key in self._seen:
            self._seen.move_to_end(key)
            return dict(self._seen[key])
        view = await self._store(actor).get(session_id, actor.id)
        if view is None:
            return {}
        found = cast(Mapping[str, Sequence[str]], view.settings.get("held") or {})
        held = {kind: tuple(ids) for kind, ids in found.items()}
        self._seen[key] = held
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)
        return dict(held)

    async def create(
        self, actor: Actor, agent: str, held: Held, ref: str | None, title: str | None
    ) -> str:
        value: dict[str, JsonValue] = {kind: list(ids) for kind, ids in held.items()}
        init = SessionInit(ref=ref, spec=agent, title=title, settings={"held": value})
        found = await self._store(actor).create(actor.id, init)
        # Tether finds a `ref` by owner and ref alone, so this may be an existing session of
        # another agent, or about something else.
        if found.spec_id != agent or await self.of(found.id, actor) != held:
            raise ValueError("session_ref_conflict")
        return found.id
