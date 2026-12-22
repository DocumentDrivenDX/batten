"""Batten's binding of Tether (ADR-022): Tether runs the agent loop; batten supplies the
model through an alias, operations as tools, workflow states, policy, audit and the store.

The only batten package that imports Tether (wheel `novirhyza-batten-tether`)."""

from ._api import HostAuthenticator, mount_api
from ._audit import ObservationsAudit
from ._evals import (
    EvalCase,
    EvalError,
    EvalResult,
    Expect,
    RecordingPort,
    parse_cases,
    run_cases,
)
from ._grants import declared_grants
from ._identity import HostCredential, host_credential, tether_actor
from ._model import AliasModel, TetherBackend
from ._policy import AgentRequest, Authorize, BattenPolicy, SessionActors
from ._provider import BattenProvider
from ._runtime import AgentBindingConfig, AgentRuntime, agent_spec
from ._span import AgentCall, Attributes
from ._states import Fact, FactContext, StateUnavailable, state_digest
from ._store import (
    DEFAULT_SCHEMA,
    AgentStoreUnavailable,
    agent_store,
    provision_agent_store,
)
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
    "BATTEN_TOOL_NAMESPACE",
    "DEFAULT_SCHEMA",
    "agent_spec",
    "AgentStoreUnavailable",
    "agent_store",
    "AgentBindingConfig",
    "AgentCall",
    "AgentRequest",
    "AgentRuntime",
    "AliasModel",
    "Attributes",
    "Authorize",
    "BattenPolicy",
    "BattenProvider",
    "declared_grants",
    "EvalCase",
    "EvalError",
    "EvalResult",
    "Expect",
    "Fact",
    "FactContext",
    "host_credential",
    "HostAuthenticator",
    "HostCredential",
    "mount_api",
    "ObservationsAudit",
    "operation_tools",
    "OperationTool",
    "OutcomeUncertain",
    "parse_cases",
    "provision_agent_store",
    "RecordingPort",
    "result_text",
    "run_cases",
    "SessionActors",
    "SessionRef",
    "state_digest",
    "StateUnavailable",
    "tether_actor",
    "TetherBackend",
    "tool_key",
]
