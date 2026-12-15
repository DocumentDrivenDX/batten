"""One second's reuse of an allowed decision, for a follower's read gates only (CONTRACT-035).

Tether asks several read gates for every piece of streamed text a follower is shown, and each
would resolve and decide every held resource again. A stream therefore keeps what it was allowed
for one second. A turn and a dispatch never see this: they run outside any stream's context."""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from batten.contracts import Actor as HostActor

from tether.client import AuthzRequest, Change

REUSE_SECONDS = 1.0
Key = tuple[HostActor, str, str, str]
"""The actor, the session, and the held resource's kind and id."""


class Reuse:
    """What one stream was allowed, and when each question was asked. Never a refusal."""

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


_stream: ContextVar[Reuse | None] = ContextVar("batten_agent_stream", default=None)


@contextmanager
def streaming(reuse: Reuse | None = None) -> Generator[None]:
    """The gates asked inside belong to one follower's stream."""
    token = _stream.set(reuse or Reuse())
    try:
        yield
    finally:
        _stream.reset(token)


def reuse_for(request: AuthzRequest) -> Reuse | None:
    return _stream.get() if request.action == "read_session" else None


async def followed(changes: AsyncIterator[Change]) -> AsyncGenerator[Change]:
    """`changes`, read inside one stream. The context is left before each change is handed
    over, so nothing the reader then does is part of the stream."""
    reuse = _stream.get() or Reuse()
    try:
        while True:
            with streaming(reuse):
                try:
                    change = await anext(changes)
                except StopAsyncIteration:
                    return
            yield change
    finally:
        if isinstance(changes, AsyncGenerator):
            await changes.aclose()
