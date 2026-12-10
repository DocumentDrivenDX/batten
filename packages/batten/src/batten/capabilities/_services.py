"""Service binding: admit the declared consumer against a catalog, then serve clients."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from batten.contracts import ExecutionScope
from batten.services import (
    Catalog,
    Services,
    ServicesError,
    Store,
    create_services,
    validate_catalog,
)

from ._authority import Capture, ScopeAuthority, ScopeGate


@dataclass(frozen=True)
class ServicesBindingConfig:
    """Operator configuration: the verified catalog snapshot, the binding store, the
    deployment revision, whether a provider's application revision is still admitted, and
    whether the caller's grants allow an export (`grants(subject, export)`)."""

    catalog: Catalog
    store: Store
    deployment: str
    admitted: Callable[[str], bool]
    grants: Callable[[str, str], bool]


class ServicesWiring:
    """The declared consumer and, once admitted, the binding configuration."""

    def __init__(
        self,
        declared: object | None,
        binding: ServicesBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self.binding, self._gate, self._capture = binding, gate, capture
        self.consumer = ""
        if declared is not None:
            if not isinstance(declared, Mapping) or set(declared) != {"consumer"}:
                raise ServicesError("declaration_invalid", "service_binding")
            consumer = declared["consumer"]
            if not isinstance(consumer, str) or not consumer:
                raise ServicesError("declaration_invalid", "consumer")
            self.consumer = consumer

    def admit(self) -> None:
        if not self.consumer:
            return
        if self.binding is None:
            raise ServicesError("service_unavailable", "no catalog bound")
        validate_catalog(self.binding.catalog)
        if self.consumer not in {a.id for a in self.binding.catalog.applications}:
            raise ServicesError("declaration_invalid", "consumer")

    def build(self, scope: ExecutionScope) -> Services:
        binding = self.binding
        if not self.consumer or binding is None:
            raise ServicesError("service_unavailable")
        subject = scope.principal.subject
        return create_services(
            self.consumer,
            binding.catalog,
            binding.store,
            binding.deployment,
            binding.admitted,
            lambda export: binding.grants(subject, export),
            ScopeAuthority(self._gate, scope, self._capture, ServicesError),
        )
