"""One Tether client host per batten application (CONTRACT-033 composition).

The host builds it from the application's `agents` settings, its declared operations and the
existing `ModelBindingConfig`; no new model configuration type is added."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Self

from batten.agent import AgentDeclaration, check_agents, parse_agents
from batten.capabilities import ModelBindingConfig
from batten.contracts import Actor as HostActor
from batten.contracts import Operation
from batten.model import AliasSpec
from pydantic import JsonValue

from tether.client import Actor as TetherActor
from tether.client import (
    AgentSpec,
    ClientHost,
    ClientLimits,
    ClientPorts,
    ClientProtocol,
    ClientSettings,
    ContextConfig,
    ExecutionLimits,
    ModelExecutionLimits,
    ProvidedStorage,
    TokenEstimator,
    VolatileSettings,
)

from ._audit import ObservationsAudit
from ._identity import Token, tether_actor
from ._model import AliasModel, Capture
from ._policy import Authorize, BattenPolicy, Guard, SessionActors
from ._provider import BattenProvider
from ._span import Attributes
from ._states import Fact, States, state_digest
from ._tools import InvokingHost, operation_tools


@dataclass(frozen=True)
class AgentBindingConfig:
    """Operator configuration for the Tether client host.

    `storage` is Tether's PostgreSQL store (`tether.client.postgres.PostgresResources`
    `.storage`) in its own schema, migrated by a provisioning identity, never here (ADR-021).
    None is Tether's process-only store, for tests and a host that declares itself
    single-process and volatile. `context` holds Tether's model limits per alias."""

    context: ContextConfig
    estimator: TokenEstimator
    client_limits: ClientLimits
    model_limits: ModelExecutionLimits
    storage: ProvidedStorage | None = None
    execution_limits: ExecutionLimits | None = None
    fact_timeout_seconds: float = 2.0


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
    """Owns the Tether client host; `client(actor)` is the only way in.

    `aliases` are the application's declared model aliases (their output caps bound every
    agent request) and `guard` the ledger check, both required: a host with no ledger passes
    `declared_grants(agents, aliases)`."""

    def __init__(self, host: ClientHost, agents: tuple[AgentDeclaration, ...]) -> None:
        self._host, self.agents = host, agents

    @classmethod
    async def open(
        cls,
        *,
        host: InvokingHost,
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
        actors = SessionActors()
        states = States(host, tuple(operations), facts, binding.fact_timeout_seconds)
        provider = BattenProvider(
            agents,
            actors=actors,
            states=states,
            capture=capture,
            guard=guard,
            authorize=authorize,
        )
        storage = binding.storage if binding.storage is not None else VolatileSettings()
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
            policy=BattenPolicy(actors, guard, authorize),
            client_limits=binding.client_limits,
            model_limits=binding.model_limits,
            context_config=binding.context,
            estimator=binding.estimator,
            specs=tuple(agent_spec(a) for a in agents),
            tools=operation_tools(agents, tuple(operations), host, application),
            identity_mode="caller",  # the alias binding decides what is sent (AliasModel)
            resume="off",
            default_spec=agents[0].id,
        )
        ports = ClientPorts(
            providers=(provider,),
            audit=ObservationsAudit(capture),
            execution_limits=binding.execution_limits,
        )
        return cls(await ClientHost.from_ports(settings_, ports=ports), agents)

    def clients(self, actor: TetherActor) -> ClientProtocol:
        """`tether.client.ClientProvider` for the mounted web API."""
        return self._host.client(actor)

    def client(
        self,
        actor: HostActor,
        *,
        roles: frozenset[str] = frozenset(),
        token: Token | None = None,
    ) -> ClientProtocol:
        return self._host.client(tether_actor(actor, roles=roles, token=token))

    async def aclose(self) -> bool:
        return await self._host.aclose()
