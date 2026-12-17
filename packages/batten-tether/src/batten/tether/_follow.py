"""A follower's stream: what its read gates may reuse, and the one row each event writes.

Tether asks several read gates for every piece of streamed text a follower is shown, and each
would resolve and decide every held resource again. A stream therefore keeps what it was allowed
for one second (CONTRACT-035). A turn, and a read of its result, keep their own answers in
the same way, each in a `Reuse` that no stream sees (`_session.py`). A dispatch reuses nothing.

Those gates are asked up to four times for each event. Every one is still asked and a refusal is
recorded as any other, but an allowed one writes nothing. The stream writes one row as it opens
and one for each event just before it is handed over (CONTRACT-033, Audit)."""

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
"""The reason of an allowed decision that a stream records by itself. Tether replaces a reason it
does not know, so its record of the gate says `other` (`_audit.py`)."""
Key = tuple[HostActor, str, str, str]
"""The actor, the session, and the held resource's kind and id."""

Record = Callable[[HostActor, str, str | None, str], Awaitable[None]]
"""Writes a stream's row, or raises: actor, followed resource, session, what happened."""


class Reuse:
    """What one stream, turn or read of a result was allowed, and when each question was asked.
    Never a refusal."""

    def __init__(self) -> None:
        self._asked: dict[Key, float] = {}

    def now(self) -> float:
        return monotonic()

    def allowed(self, key: Key) -> bool:
        asked = self._asked.get(key)
        return asked is not None and 0 <= self.now() - asked < REUSE_SECONDS

    def keep(self, key: Key, asked: float) -> None:
        """`asked` is the time before the rows were read, so that nothing older is reused."""
        oldest = asked - REUSE_SECONDS
        self._asked = {k: at for k, at in self._asked.items() if at > oldest}
        self._asked[key] = asked


class Stream(Reuse):
    """`following` is set once Tether's own feed is read. The gates before it belong to the
    request that asks for the stream, and are recorded like any other."""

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
        """Call this after the event's last gate. When it raises, do not hand the event over."""
        await self._write(session, f"event={event}")

    async def _write(self, session: str | None, what: str) -> None:
        self.unrecorded = True  # until the row is written, also when this is cancelled
        if self._row is None:
            raise ExecutionDenied(UNRECORDED)
        actor, resource, record = self._row
        # What the application's attributes function reads is not the stream's.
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
    """The gates asked inside belong to one follower's stream."""
    stream = stream or Stream()
    token = _stream.set(stream)
    try:
        yield stream
    finally:
        _stream.reset(token)


def stream_for(request: AuthzRequest) -> Stream | None:
    return _stream.get() if request.action == "read_session" else None


async def followed(changes: AsyncIterator[Change]) -> AsyncGenerator[Change]:
    """`changes`, read inside one stream. The context is left before each change is handed
    over, so nothing the reader then does is part of the stream. Behind the event route the
    route's stream is used, and the route writes the rows, because it asks more gates."""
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
                    if stream.unrecorded:  # Tether says only that the gate refused
                        raise ExecutionDenied(UNRECORDED) from None
                    raise
            if outer is None:
                await stream.sent(*_named(change))
            yield change
    finally:
        if isinstance(changes, AsyncGenerator):
            await changes.aclose()


def _named(change: Change) -> tuple[str, str | None]:
    """The event's name on the HTTP route, and its session."""
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", type(change).__name__).lower()
    if isinstance(change, SessionUpdated):
        return name, change.summary.id
    return name, getattr(change, "session_id", None)
