"""The batten Tether provider (the public `Provider` protocol, no engine import)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from tether.client import (
    Actor,
    AgentSpec,
    Message,
    Refusal,
    SessionState,
    Tool,
    ToolCall,
)

from ._tools import SessionRef


class BattenProvider:
    """Provider id `batten`; Tether namespaces its refusals as `x.batten.<reason>`.

    It supplies each tool its session reference; the workflow-state hooks are added by
    the state provider (CONTRACT-033)."""

    id = "batten"
    contract = 1

    def tools(self) -> Sequence[Tool]:
        return ()

    async def capabilities(
        self, actor: Actor, session: SessionState
    ) -> Mapping[type, object]:
        return {SessionRef: SessionRef(session.id)}

    async def prompt_section(
        self, session: SessionState, spec: AgentSpec
    ) -> str | None:
        return None

    async def hidden_tools(
        self, session: SessionState, spec: AgentSpec
    ) -> frozenset[str]:
        return frozenset()

    async def before_request(
        self, session: SessionState, spec: AgentSpec, messages: tuple[Message, ...]
    ) -> tuple[Message, ...]:
        return messages

    async def before_call(
        self, session: SessionState, spec: AgentSpec, call: ToolCall
    ) -> Refusal | None:
        return None

    async def after_call(
        self, session: SessionState, spec: AgentSpec, call: ToolCall, message: Message
    ) -> Message:
        return message
