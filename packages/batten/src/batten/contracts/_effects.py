"""One way to run a capability call under the host's required audit (CONTRACT-001)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from typing import Protocol, TypeVar

T = TypeVar("T")
STARTED = "started"
UNRECORDED = "audit_unavailable"
UNCERTAIN = "uncertain"


class EffectAuthority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


_RUNNING: ContextVar[EffectAuthority | None] = ContextVar(
    "batten_running_authority", default=None
)


def running_authority() -> EffectAuthority | None:
    return _RUNNING.get()


def outcome_of(error: BaseException | None) -> str:
    if error is None:
        return "ok"
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    code = getattr(error, "code", None)
    return code if isinstance(code, str) else "failed"


async def recorded(
    authority: EffectAuthority | None,
    operation: str,
    mutation: bool,
    call: Callable[[], Awaitable[T]],
    refusal: Callable[[str, str], Exception],
    outcome: Callable[[BaseException | None], str] = outcome_of,
) -> T:
    if authority is None:
        return await call()
    try:
        await authority.check(operation)
    except Exception as error:
        with suppress(Exception):
            await authority.observe(operation, outcome(error), mutation)
        raise
    try:
        await authority.observe(operation, STARTED, mutation)
    except Exception:
        raise refusal(UNRECORDED, operation) from None
    lost = UNCERTAIN if mutation else UNRECORDED
    running = _RUNNING.set(authority)
    try:
        result = await call()
    except BaseException as error:
        try:
            await authority.observe(operation, outcome(error), mutation)
        except Exception:
            if isinstance(error, Exception):
                raise refusal(lost, operation) from None
        raise
    finally:
        _RUNNING.reset(running)
    try:
        await authority.observe(operation, outcome(None), mutation)
    except Exception:
        raise refusal(lost, operation) from None
    return result
