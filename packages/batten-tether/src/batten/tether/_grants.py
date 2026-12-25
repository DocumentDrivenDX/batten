"""Explicit grants for a host with no permission ledger; allow exactly what was declared."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from batten.agent import AgentDeclaration
from batten.model import AliasSpec

Guard = Callable[[str], Awaitable[bool]]


def declared_names(
    agents: Sequence[AgentDeclaration], aliases: Sequence[AliasSpec]
) -> frozenset[str]:
    names = {f"model:stream:{a.id}" for a in aliases}
    for agent in agents:
        names.add(f"agent:session:{agent.id}")
        names.update(f"agent:tool:{agent.id}:{t.operation}" for t in agent.tools)
    return frozenset(names)


def declared_grants(
    agents: Sequence[AgentDeclaration], aliases: Sequence[AliasSpec]
) -> Guard:
    granted = declared_names(agents, aliases)

    async def guard(operation: str) -> bool:
        return operation in granted

    return guard
