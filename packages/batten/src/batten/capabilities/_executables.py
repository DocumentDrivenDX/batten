"""Pinned executables: admit declared tools against the operator's approvals, then serve."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from batten.contracts import ExecutionScope
from batten.executables import (
    Concurrency,
    ExecutableError,
    Executables,
    ToolBinding,
    admit,
    create_executables,
    parse_declaration,
)

from ._authority import Capture, ScopeAuthority, ScopeGate


@dataclass(frozen=True)
class ExecutablesBindingConfig:
    """Operator configuration: one approval per tool (runner, pinned executable and assets,
    ceilings, approver) and the concurrency count shared by the host."""

    tools: Mapping[str, ToolBinding]
    concurrency: Concurrency = field(default_factory=Concurrency)


class ExecutablesWiring:
    def __init__(
        self,
        settings: Mapping[str, object],
        binding: ExecutablesBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self._binding, self._gate, self._capture = binding, gate, capture
        declared = settings.get("executables")
        self.declaration = parse_declaration(declared) if declared is not None else None

    def admit(self) -> None:
        declaration, binding = self.declaration, self._binding
        if declaration is None:
            return
        if binding is None:
            raise ExecutableError("unknown_tool", "no runner bound")
        admit(declaration, binding.tools)

    def build(self, scope: ExecutionScope) -> Executables:
        declaration, binding = self.declaration, self._binding
        if declaration is None or binding is None:
            raise ExecutableError("capability_unavailable")
        authority = ScopeAuthority(self._gate, scope, self._capture, ExecutableError)
        return create_executables(
            declaration, binding.tools, binding.concurrency, authority
        )
