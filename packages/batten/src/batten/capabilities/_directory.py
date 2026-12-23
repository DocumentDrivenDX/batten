from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import Actor, ExecutionScope
from batten.directory import (
    Backend,
    DirectoryError,
    IdentityDirectory,
    create_directory,
    parse_directory,
)

from ._authority import Capture, ScopeAuthority, ScopeGate


class DirectoryContext(Protocol):
    def directory(self) -> IdentityDirectory: ...


@dataclass(frozen=True)
class DirectoryBindingConfig:
    backend: Backend
    own_id: Callable[[Actor], str | None] | None = None


class DirectoryWiring:
    def __init__(
        self,
        settings: Mapping[str, object],
        binding: DirectoryBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self._binding, self._gate, self._capture = binding, gate, capture
        self._declared = (
            parse_directory(settings["directory"])
            if "directory" in settings
            else frozenset[str]()
        )

    def admit(self) -> None:
        if self._declared and self._binding is None:
            raise DirectoryError("capability_unavailable")

    def build(self, scope: ExecutionScope) -> IdentityDirectory:
        binding, actor = self._binding, scope.principal
        if binding is None:
            raise DirectoryError("capability_unavailable")
        known = binding.own_id if actor.kind == "person" else None
        return create_directory(
            self._declared,
            binding.backend,
            actor,
            None if known is None else known(actor),
            ScopeAuthority(self._gate, scope, self._capture, DirectoryError),
        )
