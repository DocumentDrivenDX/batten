"""Object storage: admit declared resources against bound providers, then serve stores."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from typing import Generic, Protocol, TypeVar, cast

from batten.contracts import ExecutionScope
from batten.directory import IdentityDirectory
from batten.storage import (
    ObjectStore,
    ProviderProfile,
    StorageError,
    parse_requirements,
)
from batten.storage import Requirement as StorageRequirement
from batten.tables.batch import BatchTables

from ._authority import Capture, ScopeGate, StorageAuthority
from ._bindings import StorageBindingConfig
from ._directory import DirectoryWiring
from ._tables import BatchTablesWiring

LOG = logging.getLogger("batten.capabilities")
T = TypeVar("T")


def profile_revision(profile: ProviderProfile) -> str:
    """A stable name for what a provider claims, so identities never cross profiles."""
    basis = "|".join([
        ",".join(sorted(profile.features)),
        profile.concurrency_domain,
        profile.publication,
    ])
    return hashlib.sha256(basis.encode()).hexdigest()[:16]


def covers(requirement: StorageRequirement, profile: ProviderProfile) -> bool:
    """A provider may satisfy `adapter_managed` natively, never the reverse."""
    domain = requirement.concurrency_domain
    return requirement.features <= profile.features and (
        domain == profile.concurrency_domain
        or (domain == "adapter_managed" and profile.concurrency_domain == "native")
    )


class StorageWiring:
    """The declared resources and their bound providers; builds one store per scope."""

    def __init__(
        self,
        declared: object | None,
        binding: StorageBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self._binding, self._gate, self._capture = binding, gate, capture
        self._specs = (
            {}
            if declared is None
            else {r.resource: r for r in parse_requirements(declared)}
        )

    def admit(self) -> None:
        """Every declared resource needs a bound provider whose profile covers it; no I/O."""
        bound = self._binding.resources if self._binding else {}
        for spec in self._specs.values():
            provider = bound.get(spec.resource)
            if provider is None:
                raise StorageError("capability_unavailable")
            if not covers(spec, provider.profile):
                raise StorageError("unsupported")

    def build(self, scope: ExecutionScope, resource: str) -> ObjectStore:
        spec = self._specs.get(resource)
        provider = (
            None if self._binding is None else self._binding.resources.get(resource)
        )
        if spec is None or provider is None:
            raise StorageError("denied")
        authority = StorageAuthority(
            self._gate, scope, self._capture, spec, profile_revision(provider.profile)
        )
        return provider.bind(authority)


class _Owner(Protocol):
    stores: StorageWiring
    tables: BatchTablesWiring
    directory: DirectoryWiring


OwnerT = TypeVar("OwnerT", bound=_Owner)


class ScopedClients(Generic[OwnerT]):
    """One live scope's memoized clients; the capability methods are added by the subclass."""

    def __init__(self, owner: OwnerT, scope: ExecutionScope) -> None:
        self._owner, self._scope = owner, scope
        self._made: dict[str, object] = {}
        self._closed = False

    def _once(self, name: str, build: Callable[[ExecutionScope], T]) -> T:
        if name not in self._made:
            self._made[name] = build(self._scope)
        return cast(T, self._made[name])

    def storage(self, resource: str) -> ObjectStore:
        if self._closed:
            raise StorageError("denied")  # a task that outlived its hook
        return self._once(
            f"storage:{resource}",
            lambda scope: self._owner.stores.build(scope, resource),
        )

    def batch_tables(self) -> BatchTables:
        return self._once("batch_tables", self._owner.tables.build)

    def directory(self) -> IdentityDirectory:
        return self._once("directory", self._owner.directory.build)

    async def aclose(self) -> None:
        """Close every store this scope opened. A provider allows a limited number of open
        stores, so one that stays open takes a place until the host restarts. A store that
        fails to close is logged and changes nothing: the caller's outcome already stands."""
        self._closed = True
        for name, client in self._made.items():
            if not name.startswith("storage:"):
                continue
            try:
                await cast(ObjectStore, client).aclose()
            except Exception:
                LOG.warning("capability.storage outcome=close_failed")
