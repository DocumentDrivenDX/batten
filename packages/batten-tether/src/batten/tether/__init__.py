"""Batten's binding of Tether (ADR-022): Tether runs the agent loop; batten supplies the
model through an alias, operations as tools, workflow states, policy, audit and the store.

The only batten package that imports Tether (wheel `novirhyza-batten-tether`)."""

from ._grants import declared_grants
from ._identity import HostCredential, host_credential, tether_actor
from ._model import AliasModel, TetherBackend
from ._provider import BattenProvider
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
    "AliasModel",
    "BattenProvider",
    "HostCredential",
    "OperationTool",
    "OutcomeUncertain",
    "SessionRef",
    "TetherBackend",
    "declared_grants",
    "host_credential",
    "operation_tools",
    "result_text",
    "tether_actor",
    "tool_key",
]
