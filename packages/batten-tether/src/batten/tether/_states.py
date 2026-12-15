"""Workflow states (CONTRACT-033): facts decide the state, the state decides the tools.

The provider recomputes the facts at the start of every model step (`prompt_section`,
`hidden_tools`) and again before every tool dispatch (`before_call`). Tether removes hidden
tools from the request; the dispatch refusal is batten's, so a model that names a hidden tool
anyway is refused `x.batten.state_tool_not_offered` and nothing is invoked.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass

from batten.agent import AgentDeclaration, StateSpec
from batten.contracts import Actor as HostActor
from batten.contracts import Operation, OperationCall, OperationOutcome

from ._tools import InvokingHost


class StateUnavailable(Exception):
    """A fact raised (`fact_error`), ran out of time (`fact_timeout`) or returned a
    non-boolean (`fact_invalid`); the step fails closed. `audit` names the fact and cause."""

    def __init__(self, fact: str, cause: str = "fact_error") -> None:
        super().__init__(fact)
        self.fact, self.cause = fact, cause

    @property
    def audit(self) -> str:
        return f"state_unavailable fact={self.fact} cause={self.cause}"


@dataclass(frozen=True)
class FactContext:
    """What a fact may read: who acts, which session, its held scope, and read-only queries
    of the application's non-mutating operations as that actor. Nothing the model said."""

    actor: HostActor
    session_id: str
    held: Mapping[str, tuple[str, ...]]
    _query: Callable[[str, Mapping[str, object]], Awaitable[OperationOutcome]]

    async def query(
        self, operation: str, inputs: Mapping[str, object] | None = None
    ) -> OperationOutcome:
        return await self._query(operation, dict(inputs or {}))


Fact = Callable[[FactContext], Awaitable[bool]]


def state_digest(states: tuple[StateSpec, ...]) -> str:
    """The digest pinned on the Tether spec, so a session keeps the states it started with."""
    table = [asdict(s) for s in states]
    return hashlib.sha256(json.dumps(table, sort_keys=True).encode()).hexdigest()


class States:
    """Resolve the current state of one agent for one session."""

    def __init__(
        self,
        host: InvokingHost,
        operations: tuple[Operation, ...],
        facts: Mapping[str, Fact],
        timeout_seconds: float,
    ) -> None:
        self._host, self._facts, self._timeout = host, dict(facts), timeout_seconds
        self._reads = frozenset(op.id for op in operations if not op.mutation)

    def _context(
        self, actor: HostActor, session_id: str, held: Mapping[str, tuple[str, ...]]
    ) -> FactContext:
        async def query(
            operation: str, inputs: Mapping[str, object]
        ) -> OperationOutcome:
            if operation not in self._reads:
                raise StateUnavailable("query_not_read_only")
            return await self._host.invoke_scoped(
                OperationCall(operation, inputs, actor)
            )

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
        """The last declared state whose `when` facts all hold. Every fact is computed, so a
        failing fact fails the step even when an earlier state would have held."""
        context = self._context(actor, session_id, held)
        values = {name: await self._fact(name, context) for name in sorted(agent.facts)}
        current = agent.states[0]
        for state in agent.states[1:]:
            if all(values[name] for name in state.when):
                current = state
        return current


class Entered:
    """The last state seen per session, so a change between steps is audited once. Bounded;
    after a restart the first step audits the state it finds."""

    def __init__(self, capacity: int = 4096) -> None:
        self._seen: OrderedDict[str, str] = OrderedDict()
        self._capacity = capacity

    def changed(self, session_id: str, state: str) -> bool:
        previous = self._seen.pop(session_id, None)
        self._seen[session_id] = state
        while len(self._seen) > self._capacity:
            self._seen.popitem(last=False)
        return previous != state
