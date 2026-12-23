"""Reads a bundled app's hook answers (CONTRACT-015): no worker action and no writes.

A read declared in `capabilities.json` `reads` has a hook and no action. The hook gets a
context whose stores and connections only read, and a `proceed` that runs nothing: it answers
`invalid` (`no_action`) and the hook decides what to return. A read is never `uncertain`,
since nothing it could do changes anything; a hook failure is `unavailable`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, cast

from batten.capabilities import Context, Hook, Proceed
from batten.contracts import OperationCall, OperationOutcome
from batten.jobs import Jobs, JobsError
from batten.network.egress import Connection, Egress, EgressError, Response
from batten.secrets import Secrets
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
        return None


class ReadConnection:
    """A declared connection that only gets. Any other method is refused before anything is
    sent, so a read that fails has changed nothing at the other service either."""

    def __init__(self, inner: Connection, ident: str) -> None:
        self._inner, self._ident = inner, ident
        self.fetch = inner.fetch

    async def request(self, method: str, path: str, **options: Any) -> Response:
        if method != "GET":
            raise EgressError("method_not_allowed", self._ident)
        return await self._inner.request(method, path, **options)


class ReadEgress:
    def __init__(self, inner: Egress) -> None:
        self._inner = inner

    def connection(self, ident: str) -> ReadConnection:
        return ReadConnection(self._inner.connection(ident), ident)


class ReadRefused(PermissionError):
    """A capability a read may not use."""

    code = "permission_denied"


class ReadContext:
    """What a read may reach, by name: storage and egress that only read, secrets and the
    directory. Every other capability is refused, one added later included, until it is
    named here."""

    def __init__(self, inner: Context) -> None:
        self._inner = inner

    def _open(self, name: str) -> Any:
        opener = getattr(self._inner, name, None)
        if opener is None:
            raise ReadRefused(f"{name} is not available")
        return opener

    def storage(self, resource: str) -> ObjectStore:
        opener = getattr(self._inner, "storage", None)
        if opener is None:
            raise StorageError("capability_unavailable")
        return cast(ObjectStore, ReadOnlyStore(opener(resource)))

    def egress(self) -> Egress:
        return cast(Egress, ReadEgress(self._open("egress")()))

    def secrets(self) -> Secrets:
        return self._open("secrets")()

    def directory(self) -> Any:
        return self._open("directory")()

    def jobs(self) -> Jobs:
        raise JobsError("permission_denied", "a read cannot start or cancel a job")

    def __getattr__(self, name: str) -> Callable[..., object]:
        if name.startswith("_"):
            raise AttributeError(name)

        def refuse(*_: object, **__: object) -> object:
            raise ReadRefused(f"a read cannot use {name}")

        return refuse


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
