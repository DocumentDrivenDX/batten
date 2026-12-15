"""One attempt's authority, deadline, effect and safe metrics, and the bounded native call."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TypeVar

from batten.storage import Authority, StorageError

from ._api import FilesApi, FilesResponse

T = TypeVar("T")
MUTATING = frozenset({"PUT", "POST", "DELETE"})


@dataclass
class Attempt:
    effect: str = "none"
    changed: bool = False  # a native change was confirmed
    features: frozenset[str] = frozenset()
    started: float = field(default_factory=time.monotonic)
    deadline: float = 0.0
    metrics: dict[str, int | float | None] = field(
        default_factory=lambda: {
            "bytes_read": 0,
            "bytes_written": 0,
            "scanned_entries": 0,
            "returned_items": 0,
            "retry_attempts": 0,
            "native_requests": 0,
        }
    )

    def renew(self, timeout: float) -> None:
        self.deadline = time.monotonic() + timeout

    def count(self, name: str, amount: int = 1) -> None:
        value = self.metrics.get(name) or 0
        self.metrics[name] = value + amount


CURRENT: ContextVar[Attempt | None] = ContextVar("batten_volumes_attempt", default=None)


def translate(error: BaseException, effect: str) -> StorageError:
    if isinstance(error, StorageError):
        return StorageError(
            error.code,
            "unknown" if effect == "unknown" else error.effect,
            error.incident_id,
        )
    code = "io_failure"
    if isinstance(error, TimeoutError):
        code = "timeout"
    return StorageError(code, effect)


class Scope:
    """What one bound store may do: authorize, capture, call native, never leak native text."""

    def __init__(
        self,
        authority: Authority,
        timeout_ms: int,
        ready: Callable[[], bool],
        semaphore: asyncio.Semaphore,
        resolve: Callable[[], Awaitable[FilesApi]],
    ) -> None:
        self.authority, self.timeout, self.ready = authority, timeout_ms / 1000, ready
        self.semaphore, self.resolve = semaphore, resolve
        self.closed = False
        self.tasks: set[asyncio.Task[object]] = set()
        self.closers: list[Callable[[], Awaitable[object]]] = []

    async def authorize(
        self, operation: str, key: str, extra: frozenset[str] = frozenset()
    ) -> None:
        if self.closed or not self.ready():
            raise StorageError("denied")
        attempt = CURRENT.get()
        features = attempt.features if attempt else frozenset()
        await self.authority.check(operation, key, features | extra)

    async def permits(self, operation: str, key: str, feature: str) -> bool:
        try:
            await self.authorize(operation, key, frozenset({feature}))
        except StorageError as error:
            if error.code not in {"denied", "unsupported"}:
                raise
            return False
        return True

    async def capture(
        self, operation: str, code: str, effect: str, incident: str
    ) -> None:
        attempt = CURRENT.get()
        metrics: dict[str, int | float | None] = (
            dict(attempt.metrics) if attempt else {}
        )
        if attempt:
            metrics["duration_ms"] = (time.monotonic() - attempt.started) * 1000
        try:
            await self.authority.observe(
                operation, code, effect, incident, MappingProxyType(metrics)
            )
        except Exception:
            raise StorageError("unavailable", effect, incident) from None

    async def run(
        self,
        operation: str,
        key: str,
        action: Callable[[Attempt], Awaitable[T]],
        *,
        features: frozenset[str] = frozenset(),
    ) -> T:
        attempt = Attempt(features=features)
        attempt.renew(self.timeout)
        token, incident = CURRENT.set(attempt), uuid.uuid4().hex
        task = asyncio.current_task()
        if task is not None:
            self.tasks.add(task)
        try:
            try:
                async with asyncio.timeout(self.timeout):
                    await self.authorize(operation, key)
                    await self.capture(operation, "started", "none", incident)
                    result = await action(attempt)
                    await self._complete(operation, attempt, incident)
                    return result
            except asyncio.CancelledError:
                await self._cancelled(operation, attempt, incident)
                raise
            except Exception as error:
                translated = translate(error, attempt.effect)
                failure = StorageError(translated.code, translated.effect, incident)
            await self.capture(
                operation, failure.code, failure.effect, failure.incident_id
            )
        finally:
            CURRENT.reset(token)
            if task is not None:
                self.tasks.discard(task)
        raise failure from None

    @asynccontextmanager
    async def session(
        self, operation: str, key: str, features: frozenset[str] = frozenset()
    ) -> AsyncGenerator[Attempt]:
        """Like `run` for work the caller consumes piece by piece (a read stream): authority
        first, one audit frame at the end, and each native call bounded by `renew`."""
        attempt = Attempt(features=features)
        attempt.renew(self.timeout)
        token, incident = CURRENT.set(attempt), uuid.uuid4().hex
        try:
            try:
                await self.authorize(operation, key)
                await self.capture(operation, "started", "none", incident)
                yield attempt
            except asyncio.CancelledError:
                await self._cancelled(operation, attempt, incident)
                raise
            except Exception as error:
                translated = translate(error, attempt.effect)
                failure = StorageError(translated.code, translated.effect, incident)
            else:
                await self.capture(operation, "complete", "none", incident)
                return
            await self.capture(
                operation, failure.code, failure.effect, failure.incident_id
            )
            raise failure from None
        finally:
            CURRENT.reset(token)

    async def _complete(self, operation: str, attempt: Attempt, incident: str) -> None:
        """Record success. Until that returns, a confirmed change counts as unknown, so a
        failed record, a timeout or a cancellation never says that nothing happened."""
        attempt.effect = "unknown" if attempt.changed else "none"
        try:
            await self.capture(operation, "complete", "none", incident)
        except StorageError as error:
            raise StorageError(error.code, attempt.effect, incident) from None
        attempt.effect = "none"

    async def _cancelled(self, operation: str, attempt: Attempt, incident: str) -> None:
        try:
            await self.capture(operation, "cancelled", attempt.effect, incident)
        except StorageError:
            pass

    async def call(
        self,
        api: FilesApi,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FilesResponse:
        """One native request, bounded by the attempt's deadline and the transfer semaphore.

        The semaphore is held until the worker thread returns, so cancelling the awaiting task
        cannot exceed the bound. A started mutation is `unknown` until a definitive answer."""
        attempt = CURRENT.get()
        if attempt is None:
            raise StorageError("io_failure")
        remaining = attempt.deadline - time.monotonic()
        if remaining <= 0:
            raise StorageError("timeout", attempt.effect)
        mutating = method in MUTATING
        async with self.semaphore:
            if mutating:
                attempt.effect = "unknown"
            attempt.count("native_requests")
            worker = asyncio.ensure_future(
                asyncio.to_thread(
                    api.request,
                    method,
                    path,
                    query=query,
                    headers=headers,
                    body=body,
                    timeout=remaining,
                )
            )
            try:
                response = await asyncio.shield(worker)
            except asyncio.CancelledError:
                await asyncio.wait({worker})
                if not worker.cancelled():
                    worker.exception()
                raise
            except OSError as error:
                raise translate(error, attempt.effect) from None
        if mutating and response.status < 500 and not 200 <= response.status < 300:
            attempt.effect = "none"
        elif mutating and response.status < 300:
            attempt.changed = True
        return response

    async def close(self) -> None:
        self.closed = True
        pending = self.tasks - {asyncio.current_task()}
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for close in tuple(self.closers):
            await close()
        self.closers.clear()
