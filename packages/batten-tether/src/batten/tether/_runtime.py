"""One Tether client host per batten application (CONTRACT-033)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Self, cast

from batten.agent import AgentDeclaration, check_agents, parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor as HostActor
from batten.contracts import Operation
from batten.model import AliasSpec
from pydantic import JsonValue

from tether.client import Actor as TetherActor
from tether.client import (
    AgentSpec,
    AuthzRequest,
    ClientHost,
    ClientLimits,
    ClientPorts,
    ClientProtocol,
    ClientSettings,
    ContextConfig,
    ExecutionDenied,
    ExecutionLimits,
    ModelExecutionLimits,
    ProvidedStorage,
    SessionStore,
    TelemetryLimits,
    TokenEstimator,
    UnknownSession,
    VolatileSettings,
)

from ._audit import ObservationsAudit
from ._entitlements import EntitledHost, SessionEntitlements
from ._identity import Token, tether_actor
from ._model import AliasModel, Capture
from ._policy import Authorize, BattenPolicy, Guard, SessionActors
from ._provider import BattenProvider
from ._reads import Reader
from ._session import Held, HeldScopes, SessionClient, checked
from ._span import AgentCall, Attributes
from ._states import Fact, States, state_digest
from ._store import STORE_ACTOR, TURN_ENTRIES, turn_entries
from ._tools import operation_tools

LOOKUP_ENTRIES = (100, 10_000)
VOLATILE_ENTRIES = 1_000
LOST = ("undelivered", "dropped_full", "dropped_bytes", "failed")


@dataclass(frozen=True)
class AgentBindingConfig:
    """Operator configuration for the Tether client host; `storage` follows ADR-021."""

    context: ContextConfig
    estimator: TokenEstimator
    client_limits: ClientLimits
    model_limits: ModelExecutionLimits
    storage: ProvidedStorage | None = None
    execution_limits: ExecutionLimits | None = None
    fact_timeout_seconds: float = 2.0
    settle_timeout_seconds: float = 5.0

    def __post_init__(self) -> None:
        low, high = LOOKUP_ENTRIES
        if not low <= self.client_limits.max_lookup_entries <= high:
            raise ValueError(
                f"client_limits.max_lookup_entries must be from {low} to {high}"
            )


async def _check_store(store: SessionStore, entries: int) -> None:
    try:
        await store.for_actor(STORE_ACTOR).lookup(
            "none", STORE_ACTOR.id, kind="key", value="none", limit=entries
        )
    except UnknownSession:
        return
    except ValueError:
        raise ValueError(
            f"client_limits.max_lookup_entries is {entries}, more than the agent store reads"
        ) from None


def agent_spec(agent: AgentDeclaration) -> AgentSpec:
    ext: dict[str, JsonValue] = json.loads(json.dumps(dict(agent.ext)))
    if agent.states:
        ext["batten.states"] = state_digest(agent.states)
    return AgentSpec(
        id=agent.id,
        version=agent.version,
        title=agent.title,
        instructions=agent.instructions,
        model=agent.alias,
        tools=tuple(t.name for t in agent.tools),
        max_steps=agent.max_steps,
        ext=ext,
    )


class AgentRuntime:
    """Owns the Tether client host; `client(actor)` is the only way in."""

    def __init__(
        self,
        host: ClientHost,
        agents: tuple[AgentDeclaration, ...],
        policy: BattenPolicy,
        scopes: HeldScopes,
        capture: Capture,
        timeout_seconds: float,
        settle_seconds: float,
        audit: ObservationsAudit,
    ) -> None:
        self._host, self.agents, self._audit = host, agents, audit
        self._policy, self._scopes, self._capture = policy, scopes, capture
        self._timeout, self._settle = timeout_seconds, settle_seconds
        self._reported: dict[str, int] = {}

    @classmethod
    async def open(
        cls,
        *,
        host: EntitledHost,
        application: str,
        operations: Sequence[Operation],
        settings: object,
        model: ModelBindingConfig,
        aliases: Sequence[AliasSpec],
        capture: Capture,
        binding: AgentBindingConfig,
        guard: Guard,
        facts: Mapping[str, Fact] | None = None,
        authorize: Authorize | None = None,
        attributes: Attributes | None = None,
    ) -> Self:
        agents = parse_agents(settings)
        if not agents:
            raise ValueError("no agents declared")
        facts = dict(facts or {})
        declared = {a.id for a in aliases} & set(model.aliases)
        check_agents(agents, tuple(operations), declared, set(facts))
        reader = Reader(host, operations)
        authorize = None if authorize is None else reader.reading(authorize)
        if attributes is not None:
            attributes = reader.reading(attributes, in_turn=True)
        actors, declared = SessionActors(), host.entitlements
        entitlements = (
            None if declared is None else SessionEntitlements(declared, operations)
        )
        states = States(host, tuple(operations), facts, binding.fact_timeout_seconds)
        limits = binding.execution_limits or ExecutionLimits()
        provider = BattenProvider(
            agents,
            actors=actors,
            states=states,
            capture=capture,
            guard=guard,
            authorize=authorize,
            entitlements=entitlements,
            attributes=attributes,
            attributes_seconds=binding.fact_timeout_seconds,
            hook_seconds=limits.hook_timeout_seconds,
        )
        audit = ObservationsAudit(
            capture,
            attributes,
            binding.fact_timeout_seconds,
            actors=actors,
            operations={(a.id, t.name): t.operation for a in agents for t in a.tools},
        )
        scopes = HeldScopes()
        policy = BattenPolicy(
            actors,
            guard,
            host.still_admitted,
            authorize,
            scopes,
            entitlements,
            audit.refused,
            audit.followed,
        )
        storage = binding.storage if binding.storage is not None else VolatileSettings()
        default = VOLATILE_ENTRIES if binding.storage is None else TURN_ENTRIES
        entries = turn_entries(binding.client_limits, default)
        client_limits = binding.client_limits.model_copy(
            update={"max_lookup_entries": entries}
        )
        settings_ = ClientSettings(
            model=AliasModel(
                model,
                aliases,
                capture,
                guard,
                attributes,
                binding.fact_timeout_seconds,
            ),
            storage=storage,
            policy=policy,
            client_limits=client_limits,
            model_limits=binding.model_limits,
            context_config=binding.context,
            estimator=binding.estimator,
            specs=tuple(agent_spec(a) for a in agents),
            tools=operation_tools(agents, tuple(operations), host, application),
            identity_mode="caller",
            resume="off",
            default_spec=agents[0].id,
        )
        seconds = max(1.0, client_limits.shutdown_timeout_seconds)
        ports = ClientPorts(
            providers=(provider,),
            audit=audit,
            execution_limits=binding.execution_limits,
            telemetry_limits=TelemetryLimits(
                delivery_timeout_seconds=seconds, shutdown_timeout_seconds=seconds
            ),
        )
        opened = await ClientHost.from_ports(settings_, ports=ports)
        try:
            await _check_store(opened.store, entries)
        except BaseException:
            await opened.aclose()
            raise
        scopes.store = opened.store
        timeout = binding.client_limits.read_timeout_seconds
        return cls(
            opened,
            agents,
            policy,
            scopes,
            capture,
            timeout,
            binding.settle_timeout_seconds,
            audit,
        )

    async def start_session(
        self,
        actor: HostActor,
        agent: str,
        held: Mapping[str, Sequence[str]],
        *,
        ref: str | None = None,
        title: str | None = None,
    ) -> str:
        if agent not in {a.id for a in self.agents}:
            raise ValueError("unknown agent")
        scope, owner = checked(held), tether_actor(actor)
        async with asyncio.timeout(self._timeout):
            await self._readable(owner, f"owner:{owner.id}", scope)
            session_id = await self._scopes.create(owner, agent, scope, ref, title)
            await self._readable(owner, session_id, scope)
        described = await self._audit.describing(
            AgentCall(actor, agent, session_id, None)
        )
        async with asyncio.timeout(self._timeout):
            with described:
                await self._capture.capture(
                    actor,
                    f"agent:session:{agent}",
                    session_id,
                    "session_started",
                    False,
                )
        return session_id

    async def _readable(self, actor: TetherActor, resource: str, held: Held) -> None:
        decision = await self._policy.authorize(
            AuthzRequest(
                actor=actor, action="read_session", resource=resource, held=held
            )
        )
        if not decision.allowed:
            raise ExecutionDenied(decision.reason)

    def clients(self, actor: TetherActor) -> ClientProtocol:
        return cast(ClientProtocol, SessionClient(self._host.client(actor)))

    def client(
        self,
        actor: HostActor,
        *,
        roles: frozenset[str] = frozenset(),
        token: Token | None = None,
    ) -> ClientProtocol:
        return self.clients(tether_actor(actor, roles=roles, token=token))

    async def aclose(self) -> None:
        settled = written = False
        try:
            settled = await self._settled()
        finally:
            written = await self._audit.aclose()
        wrong: list[str] = []
        if not settled:
            wrong.append("agent turns still ending; their resources are in use")
        if not written:
            wrong.append("agent frames still being written; the log is in use")
        lost = self._lost()
        if any(lost.values()) and lost != self._reported:
            self._reported = lost
            counts = " ".join(f"{name}={count}" for name, count in lost.items())
            wrong.append(f"agent audit records were lost: {counts}")
        if wrong:
            raise RuntimeError("; ".join(wrong))

    async def _settled(self) -> bool:
        if await self._host.aclose():
            return True
        with suppress(TimeoutError):
            async with asyncio.timeout(self._settle):
                return await self._host.wait_closed()
        return False

    def _lost(self) -> dict[str, int]:
        stats = self._host.audit_stats
        lost = {name: int(getattr(stats, name)) for name in LOST}
        lost["failed"] += self._audit.failed
        return lost
