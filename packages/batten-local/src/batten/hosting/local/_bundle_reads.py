"""Reads a bundled app's hook answers (CONTRACT-015): no worker action and no writes.

A read declared in `capabilities.json` `reads` has a hook and no action. The hook gets a
context whose stores only read, and a `proceed` that runs nothing: it answers `invalid`
(`no_action`) and the hook decides what to return. A read is never `uncertain`, since
nothing it did can have changed anything; a hook failure is `unavailable`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import cast

from batten.capabilities import Context, Hook, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.jobs import Jobs, JobsError
from batten.storage import ObjectStore, StorageError

NO_ACTION = "no_action"


class ReadOnlyStore:
    """An `ObjectStore` that reads, stats and lists. Every write is refused (`denied`)
    before the provider is reached, as a write outside the declaration is."""

    def __init__(self, inner: ObjectStore) -> None:
        self._inner = inner
        self.open_read = inner.open_read
        self.stat = inner.stat
        self.list = inner.list
        self.upload_status = inner.upload_status
        self.list_parts = inner.list_parts

    async def _refuse(self, *_: object, **__: object) -> object:
        raise StorageError("denied")

    write = delete = begin_upload = write_part = complete_upload = abort_upload = (
        _refuse
    )

    async def aclose(self) -> None:
        return None  # the scope that opened the store closes it when the hook ends


class ReadContext:
    """The call's context for a read: its stores only read, and it cannot reach jobs.

    Everything else (egress, secrets) is the call's own context: an outbound request is
    not refused by method, because a query may be sent as a `POST`."""

    def __init__(self, inner: Context) -> None:
        self._inner = inner

    def storage(self, resource: str) -> ObjectStore:
        opener = getattr(self._inner, "storage", None)
        if opener is None:
            raise StorageError("capability_unavailable")
        return cast(ObjectStore, ReadOnlyStore(opener(resource)))

    def jobs(self) -> Jobs:
        raise JobsError("permission_denied", "a read cannot start or cancel a job")

    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)


def read_hook(hook: Hook) -> Hook:
    """`hook` as the answer to a read: read-only context, a `proceed` that runs nothing."""

    async def answer(
        call: OperationCall, context: Context, proceed: Proceed
    ) -> OperationOutcome:
        async def nothing(
            inputs: Mapping[str, object] | None = None,
        ) -> OperationOutcome:
            return OperationOutcome("invalid", call.key or "", {}, NO_ACTION)

        outcome = await hook(call, cast(Context, ReadContext(context)), nothing)
        if outcome.status == "uncertain":
            return replace(outcome, status="unavailable")
        return outcome

    return answer
