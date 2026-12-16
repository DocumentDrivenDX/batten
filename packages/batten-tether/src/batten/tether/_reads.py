"""Read-only queries for the functions an application gives the binding (CONTRACT-033).

State facts, `authorize` and `attributes` read through the same `Reader`: the application's
declared operations that change nothing, as the session's person, through the host's own gate,
which records each one."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, field, replace
from typing import TypeVar

from batten.contracts import Actor, Operation, OperationCall, OperationOutcome

from ._tools import InvokingHost

Query = Callable[[str, Mapping[str, object]], Awaitable[OperationOutcome]]


async def _unbound(operation: str, inputs: Mapping[str, object]) -> OperationOutcome:
    raise PermissionError("query_unbound")


@dataclass(frozen=True)
class Asked:
    """What a function is asked about, with `query` to read as `actor`. `query` works only
    until the function returns, and only in a call the runtime makes."""

    actor: Actor
    _query: Query = field(default=_unbound, kw_only=True, repr=False, compare=False)

    async def query(
        self, operation: str, inputs: Mapping[str, object] | None = None
    ) -> OperationOutcome:
        return await self._query(operation, dict(inputs or {}))


About = TypeVar("About", bound=Asked)
Answer = TypeVar("Answer")


class Reader:
    def __init__(self, host: InvokingHost, operations: Sequence[Operation]) -> None:
        self._host = host
        self._reads = frozenset(op.id for op in operations if not op.mutation)

    async def read(
        self, actor: Actor, operation: str, inputs: Mapping[str, object]
    ) -> OperationOutcome:
        if operation not in self._reads:
            raise PermissionError("query_not_read_only")
        return await self._host.invoke_scoped(OperationCall(operation, inputs, actor))

    def reading(
        self, function: Callable[[About], Awaitable[Answer]], *, in_turn: bool = False
    ) -> Callable[[About], Awaitable[Answer]]:
        """`function`, able to query. When a query did not succeed there is no answer, even if
        the function ignored that: `authorize` then denies and `attributes` are omitted.

        `in_turn` runs the function's queries one at a time, so that describing frames never
        takes more than one of the host's places from the calls people make."""
        place = asyncio.Lock() if in_turn else nullcontext()

        async def asked(about: About) -> Answer:
            reads = _Reads(self, about.actor, place)
            try:
                answer = await function(replace(about, _query=reads.query))
            finally:
                reads.returned = True
            if reads.failed:
                raise PermissionError("query_failed")
            return answer

        return asked


class _Reads:
    """The queries of one call of a function."""

    def __init__(
        self, reader: Reader, actor: Actor, place: AbstractAsyncContextManager[None]
    ) -> None:
        self._reader, self._actor, self._place = reader, actor, place
        self.failed = self.returned = False

    async def query(
        self, operation: str, inputs: Mapping[str, object]
    ) -> OperationOutcome:
        if self.returned:
            raise PermissionError("query_after_return")
        try:
            async with self._place:
                outcome = await self._reader.read(self._actor, operation, inputs)
        except BaseException:
            self.failed = True
            raise
        self.failed = self.failed or outcome.status != "succeeded"
        return outcome
