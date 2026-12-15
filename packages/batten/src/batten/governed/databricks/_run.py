"""One statement on the Databricks SQL statement API, from submit to its last result chunk.

A statement goes on running after the API stops waiting for it, so this polls it, cancels it when
the time is up or the caller leaves, and never reports a write as failed unless the platform said
that it failed."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, TypeVar, cast

from batten.governed import GovernedError

T = TypeVar("T")
DENIED = ("PERMISSION_DENIED", "INSUFFICIENT_PERMISSIONS", "UNAUTHORIZED")
# The platform refused the request itself, so no statement exists.
REFUSED = (
    "BAD_REQUEST",
    "INVALID_PARAMETER_VALUE",
    "NOT_FOUND",
    "RESOURCE_DOES_NOT_EXIST",
    "RESOURCE_EXHAUSTED",
    "REQUEST_LIMIT_EXCEEDED",
    "UNAUTHENTICATED",
)
WAITING = ("PENDING", "RUNNING")
FIRST_POLL, SLOWEST_POLL = 0.2, 2.0
LOST_POLLS = 3
AFTER_CANCEL = 3.0
"""How long to wait for a statement to say how it ended after it was cancelled."""

_LEFT_BEHIND: set[asyncio.Task[None]] = set()


def text(value: object) -> str:
    return str(getattr(value, "value", value) or "")


def state_of(response: object) -> str:
    return text(getattr(getattr(response, "status", None), "state", ""))


def waiting(response: object) -> bool:
    """Whether the statement has not said that it ended. None is no answer yet."""
    return response is None or state_of(response) in WAITING


def id_of(response: object) -> str:
    return text(getattr(response, "statement_id", None))


@dataclass
class StatementRun:
    """`write` decides what an unknown ending means: `uncertain` for a write, which must not
    be repeated blindly, and `unavailable` for a read."""

    api: Any
    write: bool
    seconds: float
    clock: Callable[[], float] = time.monotonic

    def __post_init__(self) -> None:
        self._ends = self.clock() + self.seconds

    def unknown(self, why: str) -> GovernedError:
        return GovernedError("uncertain" if self.write else "unavailable", why)

    async def finished(self, **statement: object) -> object:
        """The response of the statement once it has succeeded, or the error that says how it
        ended."""
        response = await self._submit(statement)
        id = id_of(response)
        try:
            if waiting(response):
                response = await self._poll(id)
            if waiting(response):
                response = await self._stopped(id)
        except asyncio.CancelledError:
            self._leave(self._cancel(id))
            raise
        self._check(response)
        return response

    async def rows(self, response: object, most: int) -> list[list[object]]:
        """The rows of every chunk, up to `most`."""
        result = getattr(response, "result", None)
        found, last = _rows(result), 0
        while (following := getattr(result, "next_chunk_index", None)) is not None:
            if len(found) >= most:
                break
            if type(following) is not int or following <= last:
                raise GovernedError("unavailable", "result")
            if self.clock() >= self._ends:
                raise GovernedError("unavailable", "timeout")
            last = following
            try:
                result = await asyncio.to_thread(
                    self.api.get_statement_result_chunk_n, id_of(response), following
                )
            except Exception:
                raise GovernedError("unavailable", "result") from None
            found.extend(_rows(result))
        return found[:most]

    async def _submit(self, statement: dict[str, object]) -> object:
        sending = asyncio.create_task(
            asyncio.to_thread(self.api.execute_statement, **statement)
        )
        try:
            return await asyncio.shield(sending)
        except asyncio.CancelledError:
            self._leave(self._cancel_sent(sending))
            raise
        except Exception as error:
            code = text(getattr(error, "error_code", "")).upper()
            if any(marker in code for marker in DENIED):
                raise GovernedError("permission_denied", "platform") from None
            if any(marker == code for marker in REFUSED):
                raise GovernedError("unavailable", "refused") from None
            raise self.unknown("submit") from None

    async def _poll(self, id: str) -> object:
        """The last response seen before the statement ended or the time was up."""
        response: object = None
        pause, lost = FIRST_POLL, 0
        while waiting(response):
            left = self._ends - self.clock()
            if left <= 0:
                break
            await asyncio.sleep(min(pause, left))
            pause = min(pause * 2, SLOWEST_POLL)
            try:
                response = await asyncio.to_thread(self.api.get_statement, id)
                lost = 0
            except Exception:
                lost += 1
                if lost >= LOST_POLLS:
                    await self._cancel(id)
                    raise self.unknown("status") from None
        return response

    async def _stopped(self, id: str) -> object:
        """Cancel, then see how the statement ended: it may have finished first."""
        await self._cancel(id)
        self._ends = self.clock() + AFTER_CANCEL
        response = await self._poll(id)
        if waiting(response):
            raise self.unknown("timeout")
        return response

    def _check(self, response: object) -> None:
        state = state_of(response)
        if state == "SUCCEEDED":
            return
        if state != "FAILED":  # cancelled, or ended with nothing to read
            raise self.unknown(state or "state")
        error = getattr(getattr(response, "status", None), "error", None)
        code = text(getattr(error, "error_code", "")) + text(
            getattr(error, "message", "")
        )
        if any(marker in code.upper() for marker in DENIED):
            raise GovernedError("permission_denied", "platform")
        raise GovernedError("unavailable", state)

    async def _cancel(self, id: str) -> None:
        try:
            await asyncio.to_thread(self.api.cancel_execution, id)
        except Exception:
            return  # the platform ends it at its own limit

    async def _cancel_sent(self, sending: asyncio.Task[object]) -> None:
        try:
            response = await sending
        except Exception:
            return
        if waiting(response):
            await self._cancel(id_of(response))

    @staticmethod
    def _leave(work: Any) -> None:
        """Finish `work` after the caller has gone."""
        task = asyncio.create_task(work)
        _LEFT_BEHIND.add(task)
        task.add_done_callback(_LEFT_BEHIND.discard)


def _rows(result: object) -> list[list[object]]:
    data = cast(Iterable[Iterable[object]], getattr(result, "data_array", None) or [])
    return [list(row) for row in data]
