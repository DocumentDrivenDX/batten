"""One way to run a capability call under the host's required audit (CONTRACT-001)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Protocol, TypeVar

T = TypeVar("T")
STARTED = "started"
UNRECORDED = "audit_unavailable"
UNCERTAIN = "uncertain"


class EffectAuthority(Protocol):
    """Decides one capability call and records it."""

    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


def outcome_of(error: BaseException | None) -> str:
    """What the audit says about a call: `ok`, a refusal's own code, `cancelled` or
    `failed`. Never an exception's text."""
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
    """Check, record `started`, run `call`, record how it ended.

    When `started` cannot be recorded, `call` does not run and the refusal's code is
    `audit_unavailable`. When the ending cannot be recorded, the caller gets no result: a
    mutation is `uncertain`, because it may have happened, and anything else is
    `audit_unavailable`. `refusal(code, operation)` builds the capability's own error. A call
    that `check` refuses stays refused whether or not that can be recorded, and a cancelled
    call stays cancelled."""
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
    try:
        result = await call()
    except BaseException as error:
        try:
            await authority.observe(operation, outcome(error), mutation)
        except Exception:
            if isinstance(error, Exception):
                raise refusal(lost, operation) from None
        raise
    try:
        await authority.observe(operation, outcome(None), mutation)
    except Exception:
        raise refusal(lost, operation) from None
    return result
