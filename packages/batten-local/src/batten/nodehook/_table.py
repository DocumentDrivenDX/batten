"""Capability table version 1, dispatched to the context a Python hook would be given.

Each entry calls the same `Context` method a Python hook calls, so the scope gate, the
permission ledger, audit frames and limits apply unchanged. There is no second path to a
provider. Secrets are deliberately absent (SD-007 §5): no secret value enters the process.
An entry not in the table ends the process; a refusal by the capability itself comes back
to the hook as the same code a Python hook would catch."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from batten.capabilities import Context
from batten.jobs import JobsError
from batten.network.egress import EgressError
from batten.storage import StorageError

from . import _egress, _storage
from ._jobs import JobRuns
from ._wire import HookFailure, Limits, Message, Refused, shape

Handler = Callable[[Context, object], Awaitable[object]]
CAPABILITY = frozenset({"id", "capability", "method", "args"})
# Room for the reply's own fields around the base64 body, and base64's 4/3 growth.
_ENVELOPE = 1024


def refusal(ident: int, code: str) -> Message:
    return {"type": "result", "id": ident, "ok": False, "error": code}


class Table:
    def __init__(self, context: Context, limits: Limits) -> None:
        self._context = context
        runs = JobRuns()
        budget = (limits.message_bytes - _ENVELOPE) * 3 // 4

        async def read(context: Context, args: object) -> object:
            return await _storage.read(context, args, budget)

        self._handlers: dict[tuple[str, str], Handler] = {
            ("egress", "request"): _egress.request,
            ("storage", "write"): _storage.write,
            ("storage", "read"): read,
            ("storage", "stat"): _storage.stat,
            ("storage", "list"): _storage.listing,
            ("storage", "delete"): _storage.delete,
            ("jobs", "start"): runs.start,
            ("jobs", "runs"): runs.runs,
            ("jobs", "status"): runs.status,
            ("jobs", "cancel"): runs.cancel,
            ("jobs", "record"): runs.record,
        }

    async def handle(self, message: Message) -> tuple[int, Message]:
        """The reply to one `capability` message, with its id."""
        shape(message, CAPABILITY)
        ident, capability, method = (
            message["id"],
            message["capability"],
            message["method"],
        )
        if type(ident) is not int:
            raise HookFailure("malformed")
        if not isinstance(capability, str) or not isinstance(method, str):
            raise HookFailure("malformed")
        handler = self._handlers.get((capability, method))
        if handler is None:
            raise HookFailure("unknown_capability")
        try:
            value = await handler(self._context, message["args"])
        except (Refused, EgressError, StorageError, JobsError) as error:
            return ident, refusal(ident, error.code)
        return ident, {"type": "result", "id": ident, "ok": True, "value": value}
