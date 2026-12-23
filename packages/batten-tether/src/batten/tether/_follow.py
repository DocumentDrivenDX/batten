"""A follower's stream: reused read answers and the one row each event writes (CONTRACT-035)."""

from __future__ import annotations

import re
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
)
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from batten.contracts import Actor as HostActor

from tether.client import AuthzRequest, Change, ExecutionDenied, SessionUpdated

REUSE_SECONDS = 1.0
UNRECORDED = "audit_unavailable"
FOLLOWED = "followed"
Key = tuple[HostActor, str, str, str]
Record = Callable[[HostActor, str, str | None, str], Awaitable[None]]


class Reuse:
    def __init__(self) -> None:
        self._asked: dict[Key, float] = {}

    def now(self) -> float:
        return monotonic()

    def allowed(self, key: Key) -> bool:
        asked = self._asked.get(key)
        return asked is not None and 0 <= self.now() - asked < REUSE_SECONDS

    def keep(self, key: Key, asked: float) -> None:
        oldest = asked - REUSE_SECONDS
        self._asked = {k: at for k, at in self._asked.items() if at > oldest}
        self._asked[key] = asked


class Stream(Reuse):
    def __init__(self) -> None:
        super().__init__()
        self.following = self.opened = self.unrecorded = False
        self._row: tuple[HostActor, str, Record] | None = None

    async def open(
        self, actor: HostActor, resource: str, session: str | None, record: Record
    ) -> None:
        self.opened, self._row = True, (actor, resource, record)
        await self._write(session, "stream=opened")

    async def sent(self, event: str, session: str | None) -> None:
        await self._write(session, f"event={event}")

    async def _write(self, session: str | None, what: str) -> None:
        self.unrecorded = True
        if self._row is None:
            raise ExecutionDenied(UNRECORDED)
        actor, resource, record = self._row
        token = _stream.set(None)
        try:
            await record(actor, resource, session, what)
        except Exception as error:
            raise ExecutionDenied(UNRECORDED) from error
        finally:
            _stream.reset(token)
        self.unrecorded = False


_stream: ContextVar[Stream | None] = ContextVar("batten_agent_stream", default=None)


@contextmanager
def streaming(stream: Stream | None = None) -> Generator[Stream]:
    stream = stream or Stream()
    token = _stream.set(stream)
    try:
        yield stream
    finally:
        _stream.reset(token)


def stream_for(request: AuthzRequest) -> Stream | None:
    return _stream.get() if request.action == "read_session" else None


async def followed(changes: AsyncIterator[Change]) -> AsyncGenerator[Change]:
    outer = _stream.get()
    stream = outer or Stream()
    stream.following = True
    try:
        while True:
            with streaming(stream):
                try:
                    change = await anext(changes)
                except StopAsyncIteration:
                    return
                except ExecutionDenied:
                    if stream.unrecorded:
                        raise ExecutionDenied(UNRECORDED) from None
                    raise
            if outer is None:
                await stream.sent(*_named(change))
            yield change
    finally:
        if isinstance(changes, AsyncGenerator):
            await changes.aclose()


def _named(change: Change) -> tuple[str, str | None]:
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", type(change).__name__).lower()
    if isinstance(change, SessionUpdated):
        return name, change.summary.id
    return name, getattr(change, "session_id", None)
