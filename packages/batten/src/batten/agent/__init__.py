"""Portable `batten.agent/1` declaration: agents, their operation tools and their states.

`batten.tether` (wheel `novirhyza-batten-tether`) serves it through Tether."""

from ._values import (
    AgentDeclaration,
    AgentError,
    StateSpec,
    ToolEntry,
    check_agents,
    check_aliases,
    parse_agents,
    parse_tool_entry,
)

__all__ = [
    "AgentDeclaration",
    "AgentError",
    "StateSpec",
    "ToolEntry",
    "check_agents",
    "check_aliases",
    "parse_agents",
    "parse_tool_entry",
]
