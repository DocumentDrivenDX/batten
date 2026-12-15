"""Declared agents on a deployed host (CONTRACT-033): one Tether runtime behind the request gate.

The host builds it from the release's `agents` settings, the operator's model binding and
`AgentOperator`, and the agent schema the stores binding names. Every turn acts as the person
who started it. `batten.tether` comes with the `tether` extra, so it is imported only when a
release declares agents."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, cast

from batten.agent import AgentDeclaration, parse_agents
from batten.capabilities import HostCapabilities
from batten.contracts import Actor, Observations, Operation
from batten.model import parse_aliases
from batten.postgres import StoreFamily
from batten.runtime import Host
from starlette.requests import Request
from starlette.routing import BaseRoute

from ._agent_store import MISSING
from ._capabilities import DatabricksBindings, model_binding
from ._deployment import Deployment
from .identity import DatabricksPersonIdentities

if TYPE_CHECKING:
    from batten.tether import (
        AgentRuntime,
        HostAuthenticator,
    )
    from tether.client import Actor as TetherActor
    from tether.client.postgres import PostgresResources

LOG = logging.getLogger("batten.agents")
RECOVERY_SECONDS = 30.0


def declared_agents(deployment: Deployment) -> tuple[AgentDeclaration, ...]:
    settings = deployment.settings
    return parse_agents(settings["agents"]) if "agents" in settings else ()


def _check_tools(deployment: Deployment, agents: Sequence[AgentDeclaration]) -> None:
    """Every tool is an operation of the release; a table command behind one is not."""
    declared = {operation.id for operation in deployment.operations}
    for agent in agents:
        for tool in agent.tools:
            if tool.operation not in declared:
                raise ValueError(
                    f"agent {agent.id} has a tool for {tool.operation}, "
                    "which the release does not declare"
                )


def check_agents(deployment: Deployment, bindings: DatabricksBindings | None) -> None:
    """Refuse, before the app serves, agents that could not run or would lose their sessions."""
    agents = declared_agents(deployment)
    if not agents:
        return
    _check_tools(deployment, agents)
    if bindings is None or bindings.agents is None:
        raise ValueError("the release declares agents; the operator must bind them")
    if bindings.agents.binding.storage is not None:
        raise ValueError("agent sessions are kept in the stores binding's agent schema")
    if deployment.stores is None or deployment.stores.agent_schema is None:
        raise ValueError("agents need an agent schema in the stores binding")
    try:
        from batten.tether import TetherBackend
    except ImportError:
        raise ValueError(MISSING) from None
    bound = {} if bindings.model is None else bindings.model.aliases
    for agent in agents:
        alias = bound.get(agent.alias)
        if alias is None or not isinstance(alias.backend, TetherBackend):
            raise ValueError(f"agent {agent.id} needs a model alias bound for agents")
        if alias.identity != "caller":
            # A turn acts as a person, so its model calls never use the App's own identity.
            raise ValueError(f"agent {agent.id} needs an alias with identity 'caller'")


@asynccontextmanager
async def opened_agents(
    deployment: Deployment,
    live: DatabricksBindings | None,
    host: Host,
    operations: Sequence[Operation],
    log: Observations,
    store: PostgresResources | None,
    family: StoreFamily | None,
    capabilities: HostCapabilities | None,
) -> AsyncGenerator[AgentRuntime | None, None]:
    """The runtime for the declared agents, or None. It closes before the host does, which
    cancels a turn that is still running."""
    if not declared_agents(deployment):
        yield None
        return
    from batten.tether import AgentRuntime

    guard = None if capabilities is None else capabilities.permissions.operation_guard
    model = None if live is None else model_binding(deployment, live, family)
    if (
        live is None
        or live.agents is None
        or model is None
        or store is None
        or guard is None
    ):
        raise ValueError("the release declares agents that are not bound")
    runtime = await AgentRuntime.open(
        host=host,
        application=deployment.artifact.id,
        operations=operations,
        settings=deployment.settings["agents"],
        model=model,
        aliases=parse_aliases(deployment.settings["model"]),
        capture=log,
        binding=replace(live.agents.binding, storage=store.storage),
        guard=guard,
        facts=live.agents.facts,
        authorize=live.agents.authorize,
        attributes=live.agents.attributes,
    )
    try:
        yield runtime
    finally:
        await runtime.aclose()


class _Recovering:
    """The host's authenticator, which also finds the person's turns that an instance left
    behind when it died. Their leases have expired; marked interrupted, they can be resumed."""

    def __init__(
        self,
        inner: HostAuthenticator,
        store: PostgresResources,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner, self._store, self._clock = inner, store, clock
        self._asked: dict[str, float] = {}

    async def actor_for(self, request: Request) -> TetherActor:
        actor = await self._inner.actor_for(request)
        now = self._clock()
        if now - self._asked.get(actor.id, -RECOVERY_SECONDS) >= RECOVERY_SECONDS:
            if len(self._asked) >= 4096:
                self._asked.clear()
            self._asked[actor.id] = now
            try:
                await self._store.recover_owner(actor)
            except Exception as error:  # the request itself meets the same store
                LOG.warning("agent turns not recovered: %s", type(error).__name__)
        return actor


def agent_route(
    runtime: AgentRuntime,
    store: PostgresResources,
    identities: DatabricksPersonIdentities,
    origin: str,
    *,
    path: str,
) -> BaseRoute:
    """Tether's web API at `<path>/agent`, as the person `RequestGate` admitted. It matches
    everything under `path`, so it goes after every other route. The request
    that starts a turn lends that turn the person's own token."""
    from batten.tether import HostAuthenticator, mount_api

    def person(request: Request) -> Actor | None:
        return getattr(request.state, "actor", None)

    def roles(actor: Actor) -> frozenset[str]:
        entry = identities.effective_people[actor.subject]
        return frozenset(cast(list[str], entry["roles"]))

    authenticator = HostAuthenticator(
        person,
        roles,
        lambda request: identities.credentials.source(request.state.actor),
    )
    return mount_api(
        runtime,
        _Recovering(authenticator, store),
        origin=origin,
        path=path,
        lend=identities.vault.lend,
    )
