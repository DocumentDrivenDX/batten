"""Close steps that all run when one of them fails."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import TracebackType


class Closing:
    """Leaving the `with` block raises the first error of the steps it ran. A later one is a note
    on that error. An error of the block itself is raised instead, with the first as its cause.

    A cancellation, KeyboardInterrupt or SystemExit is not a failed step: it ends the block at
    once, so a caller can end a close that hangs. `always` is for a step after which the rest
    must run even then, such as the drain of a host that is being stopped."""

    def __init__(self) -> None:
        self._first: BaseException | None = None

    async def always(self, step: Callable[[], Awaitable[object]]) -> None:
        """Run the first step. Whatever it raises waits for the steps that follow."""
        try:
            await step()
        except BaseException as error:
            self._first = error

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
