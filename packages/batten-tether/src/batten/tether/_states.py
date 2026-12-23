"""Workflow states (CONTRACT-033): facts decide the state, the state decides the tools."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass

from batten.agent import AgentDeclaration, StateSpec
from batten.contracts import Actor as HostActor
from batten.contracts import Operation, OperationOutcome

from ._reads import Query, Reader
from ._tools import InvokingHost


class StateUnavailable(Exception):
    def __init__(self, fact: str, cause: str = "fact_error") -> None:
        super().__init__(fact)
        self.fact, self.cause = fact, cause

    @property
    def audit(self) -> str:
        return f"state_unavailable fact={self.fact} cause={self.cause}"


@dataclass(frozen=True)
class FactContext:
    actor: HostActor
    session_id: str
    held: Mapping[str, tuple[str, ...]]
    _query: Query

    async def query(
        self, operation: str, inputs: Mapping[str, object] | None = None
    ) -> OperationOutcome:
        return await self._query(operation, dict(inputs or {}))


Fact = Callable[[FactContext], Awaitable[bool]]


def state_digest(states: tuple[StateSpec, ...]) -> str:
    table = [asdict(s) for s in states]
    return hashlib.sha256(json.dumps(table, sort_keys=True).encode()).hexdigest()


class States:
    def __init__(
        self,
        host: InvokingHost,
        operations: tuple[Operation, ...],
        facts: Mapping[str, Fact],
        timeout_seconds: float,
    ) -> None:
        self._facts, self._timeout = dict(facts), timeout_seconds
        self._reader = Reader(host, operations)

    def _context(
        self, actor: HostActor, session_id: str, held: Mapping[str, tuple[str, ...]]
    ) -> FactContext:
        async def query(
            operation: str, inputs: Mapping[str, object]
        ) -> OperationOutcome:
            return await self._reader.read(actor, operation, inputs)

        return FactContext(actor, session_id, dict(held), query)

    async def _fact(self, name: str, context: FactContext) -> bool:
        try:
            async with asyncio.timeout(self._timeout) as budget:
                value = await self._facts[name](context)
        except Exception:
            reason = "fact_timeout" if budget.expired() else "fact_error"
            raise StateUnavailable(name, reason) from None
        if type(value) is not bool:
            raise StateUnavailable(name, "fact_invalid")
        return value

    async def resolve(
        self,
        agent: AgentDeclaration,
        actor: HostActor,
        session_id: str,
        held: Mapping[str, tuple[str, ...]],
    ) -> StateSpec:
        context = self._context(actor, session_id, held)
        values = {name: await self._fact(name, context) for name in sorted(agent.facts)}
        current = agent.states[0]
        for state in agent.states[1:]:
            if all(values[name] for name in state.when):
                current = state
        return current


class Entered:
    def __init__(self, capacity: int = 4096) -> None:
        self._seen: OrderedDict[str, str] = OrderedDict()
        self._capacity = capacity

    def changed(self, session_id: str, state: str) -> bool:
        previous = self._seen.pop(session_id, None)
        self._seen[session_id] = state
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)
        return previous != state
