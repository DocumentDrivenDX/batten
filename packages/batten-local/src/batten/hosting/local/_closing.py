from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import TracebackType


class Closing:
    def __init__(self) -> None:
        self._first: BaseException | None = None

    async def always(self, step: Callable[[], Awaitable[object]]) -> None:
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
