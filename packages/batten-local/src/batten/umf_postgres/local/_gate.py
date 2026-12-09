"""The use-time `messaging/stage/<resource>` check before an action stages messages."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from batten.contracts import OperationOutcome

from . import _emit
from ._effects import Reply

_CODES = {"revoked": "permission_revoked", "expired": "permission_expired"}


def refused_staging(
    gate: Callable[[str], Awaitable[str]] | None,
    loop: asyncio.AbstractEventLoop | None,
    timeout: float,
    channels: Mapping[str, Mapping[str, Any]],
    key: str,
    reply: Reply,
) -> OperationOutcome | None:
    """Ask the ledger once per distinct resource, before any effect runs. A refusal commits
    nothing, not even a receipt; a ledger that cannot answer fails closed (CONTRACT-913)."""
    if gate is None or not reply.messages:
        return None
    found = _emit.requirements(channels)

    async def ask(resource: str) -> str:  # run_coroutine_threadsafe wants a coroutine
        return await gate(resource)

    for resource in sorted({found[m["channel"]].resource for m in reply.messages}):
        try:
            if loop is None:
                raise RuntimeError("no event loop to ask the ledger on")
            status = asyncio.run_coroutine_threadsafe(ask(resource), loop).result(
                timeout
            )
        except Exception:  # a gate that cannot answer fails closed
            status = "unavailable"
        if status == "unavailable":
            return OperationOutcome("unavailable", key, {}, "ledger_unavailable")
        if status != "approved":
            return OperationOutcome(
                "denied", key, {}, _CODES.get(status, "permission_denied")
            )
    return None
