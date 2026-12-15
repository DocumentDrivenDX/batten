"""Batten's binding of Tether (ADR-022): Tether runs the agent loop; batten supplies the
model through an alias, operations as tools, workflow states, policy, audit and the store.

The only batten package that imports Tether (wheel `novirhyza-batten-tether`)."""

from ._api import HostAuthenticator, mount_api
from ._audit import ObservationsAudit
from ._grants import declared_grants
from ._identity import HostCredential, host_credential, tether_actor
from ._model import AliasModel, TetherBackend
from ._policy import AgentRequest, BattenPolicy, SessionActors
from ._provider import BattenProvider
from ._runtime import AgentBindingConfig, AgentRuntime, agent_spec
from ._states import Fact, FactContext, StateUnavailable, state_digest
from ._store import DEFAULT_SCHEMA, agent_store, provision_agent_store
from ._tools import (
    BATTEN_TOOL_NAMESPACE,
    OperationTool,
    OutcomeUncertain,
    SessionRef,
    operation_tools,
    result_text,
    tool_key,
)

__all__ = [
    "DEFAULT_SCHEMA",
    "BATTEN_TOOL_NAMESPACE",
    "AgentBindingConfig",
    "AgentRequest",
    "AgentRuntime",
    "AliasModel",
    "BattenPolicy",
    "BattenProvider",
    "Fact",
    "FactContext",
    "HostAuthenticator",
    "HostCredential",
    "ObservationsAudit",
    "OperationTool",
    "OutcomeUncertain",
    "SessionActors",
    "SessionRef",
    "StateUnavailable",
    "TetherBackend",
    "declared_grants",
    "agent_spec",
    "agent_store",
    "host_credential",
    "mount_api",
    "operation_tools",
    "provision_agent_store",
    "result_text",
    "state_digest",
    "tether_actor",
    "tool_key",
]
