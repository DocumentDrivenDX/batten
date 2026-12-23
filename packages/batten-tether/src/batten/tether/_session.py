"""Which session a gate belongs to, and the resources that session was started about."""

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
_current: ContextVar[tuple[str, Reuse | None] | None] = ContextVar(
    "batten_agent_session", default=None
)


@contextmanager
def _within(session_id: str, reuse: Reuse | None = None) -> Generator[None]:
    token = _current.set((session_id, reuse))
    try:
        yield
    finally:
        _current.reset(token)


def session_of(request: AuthzRequest) -> str | None:
    if request.action in NAMED:
        named = request.resource
        return None if named.startswith("owner:") else named
    current = _current.get()
    return None if current is None else current[0]


def reuse_for(request: AuthzRequest) -> Reuse | None:
    stream, current = stream_for(request), _current.get()
    if stream is not None:
        return stream
    if current is None or current[0] != session_of(request):
        return None
    return current[1]


class ResultHandle:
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
    def __init__(self, capacity: int = 4096) -> None:
        self.store: SessionStore | None = None
        self._seen: OrderedDict[tuple[str, str], Held] = OrderedDict()
        self._capacity = capacity

    def _store(self, actor: Actor) -> SessionStore:
        if self.store is None:
            raise RuntimeError("the agent store is not open")
        return self.store.for_actor(actor)

    async def of(self, session_id: str, actor: Actor) -> Held:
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
        if found.spec_id != agent or await self.of(found.id, actor) != held:
            raise ValueError("session_ref_conflict")
        return found.id
