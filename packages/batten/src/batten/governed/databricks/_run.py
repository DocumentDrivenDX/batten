"""One statement on the Databricks SQL statement API, from submit to its last result chunk.

A statement goes on running after the API stops waiting for it, so this polls it, cancels it when
the time is up or the caller leaves, and never reports a write as failed unless the platform said
that it failed. Each API call runs in a thread that cannot be stopped, so no call is waited for
past the time limit: the thread is left to finish and its answer is dropped."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine, Iterable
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
"""How long to wait for a write to say how it ended after it was cancelled."""

_LEFT_BEHIND: set[asyncio.Task[Any]] = set()


class _Late(Exception):
    """The API did not answer in time."""


class _NotSent(Exception):
    """The statement was given up before it was sent."""


class _Submission:
    """Sends a statement from a worker thread, unless it is too late when the thread starts.

    The call may wait for a free thread for longer than the statement has. The caller has then
    been told that nothing was sent and may try again, so it must not be sent after that."""

    def __init__(self, send: Callable[..., object], left: Callable[[], float]) -> None:
        self._send, self._left = send, left
        self._lock = threading.Lock()
        self._abandoned = self._sent = False

    def __call__(self, **statement: object) -> object:
        with self._lock:
            if self._abandoned or not self._left():
                raise _NotSent
            self._sent = True
        return self._send(**statement)

    def abandon(self) -> bool:
        """Never send it from now on. True when it was sent already."""
        with self._lock:
            self._abandoned = True
            return self._sent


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
    be repeated blindly, and `unavailable` for a read. A read answered after its time is
    refused; a write that is known to have ended is reported as it ended."""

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
            self._leave(self._cancel(id, AFTER_CANCEL))
            raise
        self._check(response)
        self._in_time()
        return response

    def _left(self) -> float:
        return max(0.0, self._ends - self.clock())

    def _in_time(self) -> None:
        if not self.write and not self._left():
            raise self.unknown("timeout")

    async def _asked(
        self, left: float, call: Callable[..., object], *given: object, **named: object
    ) -> object:
        """The API's answer, waited for at most `left` seconds."""
        asked = asyncio.create_task(asyncio.to_thread(call, *given, **named))
        try:
            done, _ = await asyncio.wait({asked}, timeout=left)
        except asyncio.CancelledError:
            self._keep(asked)
            raise
        if not done:
            self._keep(asked)
            raise _Late
        return asked.result()

    async def rows(self, response: object, most: int) -> list[list[object]]:
        """The rows of every chunk, up to `most`."""
        result = getattr(response, "result", None)
        found, last = _rows(result), 0
        while (following := getattr(result, "next_chunk_index", None)) is not None:
            if len(found) >= most:
                break
            if type(following) is not int or following <= last:
                raise self.unknown("result")
            if not self._left():
                raise self.unknown("timeout")
            last = following
            try:
                result = await self._asked(
                    self._left(),
                    self.api.get_statement_result_chunk_n,
                    id_of(response),
                    following,
                )
            except _Late:
                raise self.unknown("timeout") from None
            except Exception:
                raise self.unknown("result") from None
            self._in_time()
            found.extend(_rows(result))
        return found[:most]

    async def _submit(self, statement: dict[str, object]) -> object:
        submission = _Submission(self.api.execute_statement, self._left)
        sending = asyncio.create_task(asyncio.to_thread(submission, **statement))
        try:
            done, _ = await asyncio.wait({sending}, timeout=self._left())
        except asyncio.CancelledError:
            self._abandon(submission, sending)
            raise
        if not done and self._abandon(submission, sending):
            raise self.unknown("timeout")
        try:
            if not done:
                raise _NotSent
            return sending.result()
        except _NotSent:  # known, for a write too: it did not happen and never will
            raise GovernedError("unavailable", "not_sent") from None
        except Exception as error:
            code = text(getattr(error, "error_code", "")).upper()
            if any(marker in code for marker in DENIED):
                raise GovernedError("permission_denied", "platform") from None
            if any(marker == code for marker in REFUSED):
                raise GovernedError("unavailable", "refused") from None
            raise self.unknown("submit") from None

    def _abandon(self, submission: _Submission, sending: asyncio.Task[object]) -> bool:
        """Give up on the statement. True when it was already sent: then it is cancelled once
        its id is known."""
        sent = submission.abandon()
        if sent:
            self._leave(self._cancel_sent(sending))
        else:
            self._keep(sending)
        return sent

    async def _poll(self, id: str) -> object:
        """The last response seen before the statement ended or the time was up."""
        response: object = None
        pause, lost = FIRST_POLL, 0
        while waiting(response):
            await asyncio.sleep(min(pause, self._left()))
            if not self._left():
                break
            pause = min(pause * 2, SLOWEST_POLL)
            try:
                response = await self._asked(self._left(), self.api.get_statement, id)
                lost = 0
            except _Late:
                break
            except Exception:
                lost += 1
                if lost >= LOST_POLLS:
                    await self._cancel(id, self._left())
                    raise self.unknown("status") from None
        return response

    async def _stopped(self, id: str) -> object:
        """Cancel. A read is over; a write gets up to `AFTER_CANCEL` seconds more to say how it
        ended, because it may have finished first."""
        if not self.write:
            self._leave(self._cancel(id, AFTER_CANCEL))
            raise self.unknown("timeout")
        self._ends = self.clock() + AFTER_CANCEL
        await self._cancel(id, AFTER_CANCEL)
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

    async def _cancel(self, id: str, left: float) -> None:
        """Ask for the statement to be cancelled, waiting at most `left` seconds."""
        try:
            await self._asked(left, self.api.cancel_execution, id)
        except Exception:
            return  # the platform ends it at its own limit

    async def _cancel_sent(self, sending: asyncio.Task[object]) -> None:
        try:
            response = await sending
        except Exception:
            return
        if waiting(response):
            await self._cancel(id_of(response), AFTER_CANCEL)

    def _leave(self, work: Coroutine[Any, Any, None]) -> None:
        """Finish `work` after the caller has gone."""
        self._keep(asyncio.create_task(work))

    @staticmethod
    def _keep(task: asyncio.Task[Any]) -> None:
        _LEFT_BEHIND.add(task)
        task.add_done_callback(_dropped)


def _dropped(task: asyncio.Task[Any]) -> None:
    _LEFT_BEHIND.discard(task)
    if not task.cancelled():
        task.exception()  # seen, so it is not logged as lost


def _rows(result: object) -> list[list[object]]:
    data = cast(Iterable[Iterable[object]], getattr(result, "data_array", None) or [])
    return [list(row) for row in data]
