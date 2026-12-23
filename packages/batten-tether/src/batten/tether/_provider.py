"""The batten Tether provider (the public `Provider` protocol, no engine import).

It supplies each tool its session reference, checks the agent and tool grants and the
agent's roles, enforces workflow states, and runs the entitlement check and the application's
record-level hook before every dispatch. Tether namespaces its refusals as `x.batten.<reason>`."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from contextlib import nullcontext

from batten.agent import AgentDeclaration, ToolEntry
from batten.contracts import AuditFacts, audited

from tether.client import (
    Actor,
    AgentSpec,
    ExecutionLimits,
    Message,
    Refusal,
    SessionState,
    Tool,
    ToolCall,
)

from ._entitlements import Refused, SessionEntitlements
from ._identity import HostCredential
from ._policy import AgentRequest, Authorize, Guard, SessionActors
from ._span import AgentCall, Attributes, Capture, described, joined
from ._states import Entered, States, StateUnavailable
from ._tools import SessionRef


async def _deny(operation: str) -> bool:
    return False


class StepRefused(Exception):
    """A step refused before the model is called; Tether ends the turn with
    `x.batten.provider_error` and the batten reason is in the audit frame."""


class BattenProvider:
    id = "batten"
    contract = 1

    def __init__(
        self,
        agents: Sequence[AgentDeclaration] = (),
        *,
        actors: SessionActors | None = None,
        states: States | None = None,
        capture: Capture | None = None,
        guard: Guard | None = None,
        authorize: Authorize | None = None,
        entitlements: SessionEntitlements | None = None,
        attributes: Attributes | None = None,
        attributes_seconds: float = 2.0,
        hook_seconds: float = ExecutionLimits().hook_timeout_seconds,
    ) -> None:
        """Tether stops a provider hook, and so the step or the call, after `hook_seconds`.
        `attributes` has at most the time that leaves a fifth of them to write the frame."""
        if agents and guard is None:
            raise ValueError(
                "an agent provider needs the ledger guard or explicit grants"
            )
        self._agents = {a.id: a for a in agents}
        self._actors = actors or SessionActors()
        self._states, self._capture = states, capture
        self._guard: Guard = guard or _deny
        self._authorize, self._entitlements = authorize, entitlements
        self._attributes, self._seconds = attributes, attributes_seconds
        self._hook_seconds = hook_seconds
        self._entered = Entered()
        self._step: dict[str, frozenset[str]] = {}

    def tools(self) -> Sequence[Tool]:
        return ()

    async def capabilities(
        self, actor: Actor, session: SessionState
    ) -> Mapping[type, object]:
        return {SessionRef: SessionRef(session.id)}

    def _describe_by(self) -> float:
        """Asked as a hook starts: when its frame must be written, described or not."""
        return asyncio.get_running_loop().time() + self._hook_seconds * 0.8

    async def _audit(
        self,
        credential: HostCredential,
        kind: str,
        agent: AgentDeclaration,
        session: str,
        status: str,
        by: float,
        operation: str | None = None,
        facts: AuditFacts | None = None,
    ) -> None:
        """`facts` name the resource an entitlement refusal is about."""
        if self._capture is None:
            return
        frame = (credential.actor, f"agent:{kind}:{agent.id}", session, status, False)
        if self._attributes is None:
            with nullcontext() if facts is None else audited(facts):
                await self._capture.capture(*frame)
            return
        left = by - asyncio.get_running_loop().time()
        call = AgentCall(credential.actor, agent.id, session, None, operation)
        found = await described(self._attributes, call, min(self._seconds, left))
        with audited(joined(found, facts)):
            await self._capture.capture(*frame)

    def _bound(
        self, session: SessionState, spec: AgentSpec
    ) -> tuple[AgentDeclaration, HostCredential] | None:
        agent = self._agents.get(spec.id)
        if agent is None:
            return None
        credential = self._actors.get(session.id, session.owner)
        if credential is None:
            raise StepRefused("session_actor_unknown")
        return agent, credential

    async def _admitted(
        self, agent: AgentDeclaration, credential: HostCredential
    ) -> str | None:
        if not await self._guard(f"agent:session:{agent.id}"):
            return "permission_unbound"
        if agent.roles and not set(agent.roles) & credential.roles:
            return "role_denied"
        return None

    async def prompt_section(
        self, session: SessionState, spec: AgentSpec
    ) -> str | None:
        by, bound = self._describe_by(), self._bound(session, spec)
        if bound is None:
            return None
        agent, credential = bound
        refused = await self._admitted(agent, credential)
        if refused is not None:
            await self._audit(credential, "refusal", agent, session.id, refused, by)
            raise StepRefused(refused)
        if not agent.states or self._states is None:
            return None
        try:
            state = await self._states.resolve(
                agent, credential.actor, session.id, session.held
            )
        except StateUnavailable as error:
            self._step[session.id] = frozenset(t.name for t in agent.tools)
            await self._audit(credential, "refusal", agent, session.id, error.audit, by)
            raise
        self._step[session.id] = frozenset(t.name for t in agent.tools) - set(
            state.tools
        )
        if self._entered.changed(session.id, state.id):
            entered = f"state_entered state={state.id}"
            await self._audit(credential, "state", agent, session.id, entered, by)
        return f"Current stage: {state.title}" + (
            f"\n\n{state.prompt}" if state.prompt else ""
        )

    async def hidden_tools(
        self, session: SessionState, spec: AgentSpec
    ) -> frozenset[str]:
        """The tools the state computed for this step does not offer (set by
        `prompt_section`, which Tether calls first for the same step)."""
        return self._step.pop(session.id, frozenset())

    async def before_request(
        self, session: SessionState, spec: AgentSpec, messages: tuple[Message, ...]
    ) -> tuple[Message, ...]:
        return messages

    async def before_call(
        self, session: SessionState, spec: AgentSpec, call: ToolCall
    ) -> Refusal | None:
        by, bound = self._describe_by(), self._bound(session, spec)
        if bound is None:
            return None
        agent, credential = bound
        entry = agent.tool(call.name)
        try:
            reason = await self._call_refusal(agent, credential, session, call, entry)
            audit = reason
        except StateUnavailable as error:
            reason, audit = "state_unavailable", error.audit
        named = entry.operation if entry is not None else None
        if reason is None and entry is not None:
            refused = await self._entitled(credential, session, call, entry.operation)
            if refused is not None:
                status = f"{refused.reason} tool={call.name}"
                await self._audit(
                    credential,
                    "refusal",
                    agent,
                    session.id,
                    status,
                    by,
                    named,
                    refused.facts,
                )
                told = "policy_unavailable" if refused.unavailable else "denied"
                return Refusal(reason=f"x.batten.{told}")
            reason = audit = await self._application(
                agent, credential, session, call, entry.operation
            )
        if reason is not None:
            status = f"{audit} tool={call.name}"
            await self._audit(
                credential, "refusal", agent, session.id, status, by, named
            )
            return Refusal(reason=f"x.batten.{reason}")
        return None

    async def _entitled(
        self,
        credential: HostCredential,
        session: SessionState,
        call: ToolCall,
        operation: str,
    ) -> Refused | None:
        """The held scope again, because it may have been revoked since the `call_tool` gate,
        then the record the call names."""
        if self._entitlements is None:
            return None
        actor, held = credential.actor, session.held
        return await self._entitlements.held(
            actor, held
        ) or await self._entitlements.record(actor, held, operation, call.arguments)

    async def _call_refusal(
        self,
        agent: AgentDeclaration,
        credential: HostCredential,
        session: SessionState,
        call: ToolCall,
        entry: ToolEntry | None,
    ) -> str | None:
        if entry is None:
            return "state_tool_not_offered"
        operation = entry.operation
        if not await self._guard(f"agent:tool:{agent.id}:{operation}"):
            return "permission_unbound"
        if agent.states and self._states is not None:
            state = await self._states.resolve(
                agent, credential.actor, session.id, session.held
            )
            if call.name not in state.tools:
                return "state_tool_not_offered"
        return None

    async def _application(
        self,
        agent: AgentDeclaration,
        credential: HostCredential,
        session: SessionState,
        call: ToolCall,
        operation: str,
    ) -> str | None:
        if self._authorize is None:
            return None
        request = AgentRequest(
            credential.actor,
            "dispatch",
            call.name,
            dict(session.held),
            agent.id,
            operation,
            dict(call.arguments),
            session.id,
        )
        try:
            allowed = await self._authorize(request)
        except Exception:
            return "policy_unavailable"
        return None if allowed is True else "denied"

    async def after_call(
        self, session: SessionState, spec: AgentSpec, call: ToolCall, message: Message
    ) -> Message:
        return message
