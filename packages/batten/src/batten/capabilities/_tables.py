"""Table commands run as the application's batch actor: admit the declared names, then serve."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from batten.contracts import ExecutionScope
from batten.tables.batch import (
    BatchTablePort,
    BatchTables,
    BatchTablesError,
    parse_batch_tables,
)

from ._authority import Capture, ScopeAuthority, ScopeGate


@dataclass(frozen=True)
class BatchTablesBindingConfig:
    """Operator configuration: the table provider's batch identity."""

    port: BatchTablePort


class BatchTablesWiring:
    def __init__(
        self,
        settings: Mapping[str, object],
        binding: BatchTablesBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self._binding, self._gate, self._capture = binding, gate, capture
        self._spec = (
            parse_batch_tables(settings["batch_tables"])
            if "batch_tables" in settings
            else None
        )

    def admit(self) -> None:
        """The provider must have been opened with every declared command."""
        bound = self._binding.port.operations if self._binding else frozenset[str]()
        if self._spec is not None and not self._spec.operations <= bound:
            raise BatchTablesError("capability_unavailable")

    def build(self, scope: ExecutionScope) -> BatchTables:
        if self._spec is None or self._binding is None:
            raise BatchTablesError("capability_unavailable")
        authority = ScopeAuthority(self._gate, scope, self._capture, BatchTablesError)
        return BatchTables(self._spec, self._binding.port, authority)
