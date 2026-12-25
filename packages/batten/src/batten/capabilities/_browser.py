from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from batten.browser import (
    Browser,
    BrowserError,
    Link,
    SourceBinding,
    Throttle,
    admit,
    create_browser,
    parse_declaration,
)
from batten.contracts import ExecutionScope
from batten.network.egress import ConnectionSpec

from ._authority import Capture, ScopeAuthority, ScopeGate


@dataclass(frozen=True)
class BrowserBindingConfig:
    sources: Mapping[str, SourceBinding]
    throttle: Throttle = field(default_factory=Throttle)


class BrowserWiring:
    def __init__(
        self,
        declared: object | None,
        binding: BrowserBindingConfig | None,
        connections: Sequence[ConnectionSpec],
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self._binding, self._gate, self._capture = binding, gate, capture
        self.declaration = parse_declaration(declared) if declared is not None else None
        self._links = {
            c.id: Link(c.host, (c.secret_purpose or c.person_audience) is not None)
            for c in connections
            if c.host is not None
        }

    @property
    def hosts(self) -> dict[str, tuple[str, ...]]:
        declared = self.declaration.sources if self.declaration else ()
        bound = self._binding.sources if self._binding else {}
        return {s.id: bound[s.id].hosts for s in declared if s.id in bound}

    def admit(self) -> None:
        declaration, binding = self.declaration, self._binding
        if declaration is None:
            return
        if binding is None:
            raise BrowserError("unknown_source", "no sandbox bound")
        admit(declaration, binding.sources, self._links)

    def build(self, scope: ExecutionScope) -> Browser:
        declaration, binding = self.declaration, self._binding
        if declaration is None or binding is None:
            raise BrowserError("capability_unavailable")
        authority = ScopeAuthority(self._gate, scope, self._capture, BrowserError)
        return create_browser(
            declaration, binding.sources, self._links, binding.throttle, authority
        )
