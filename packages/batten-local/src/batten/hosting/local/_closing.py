"""Close steps that all run when one of them fails, but not when the close is cancelled."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import TracebackType


class Closing:
    """Leaving the `with` block raises the first error of the steps it ran. A later one is a note
    on that error. An error of the block itself is raised instead, with the first as its cause.

    A cancellation, KeyboardInterrupt or SystemExit is not a failed step: it ends the block at
    once, so a caller can bound a close that hangs."""

    def __init__(self) -> None:
        self._first: BaseException | None = None

    async def run(self, *steps: Callable[[], Awaitable[object]]) -> None:
        for step in steps:
            try:
                await step()
            except Exception as error:
                if self._first is None:
                    self._first = error
                else:
                    self._first.add_note(f"Then closing also failed: {error!r}")

    def __enter__(self) -> Closing:
        return self

    def __exit__(
        self,
        _kind: type[BaseException] | None,
        error: BaseException | None,
        _trace: TracebackType | None,
    ) -> None:
        if self._first is None:
            return
        if error is None:
            raise self._first
        error.__cause__ = self._first
