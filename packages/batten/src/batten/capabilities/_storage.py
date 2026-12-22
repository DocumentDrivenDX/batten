"""Object storage: admit declared resources against bound providers, then serve stores."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from typing import Generic, Protocol, TypeVar, cast

from batten.contracts import ExecutionScope
from batten.directory import IdentityDirectory
from batten.executables import Executables
from batten.storage import (
    Absent,
    Any,
    AssignedObjects,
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
from ._executables import ExecutablesWiring
from ._invitations import Invitations, InvitationsWiring
from ._people import PeopleWiring, Person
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

    def transfer(self, scope: ExecutionScope) -> TransferStores:
        """For the host's transfer route, never for a hook: it can write assigned objects."""
        return TransferStores(self, scope)

    def create_condition(self, resource: str) -> Absent | Any:
        """How the host creates an object in its own namespace: create-only where the store
        enforces it. Elsewhere the namespace alone keeps an object from being replaced."""
        provider = self._binding.resources.get(resource) if self._binding else None
        if provider is None:
            raise StorageError("denied")
        return Absent() if "create_only" in provider.profile.features else Any()

    def build(
        self, scope: ExecutionScope, resource: str, *, assigned: bool = False
    ) -> ObjectStore:
        spec = self._specs.get(resource)
        provider = (
            None if self._binding is None else self._binding.resources.get(resource)
        )
        if spec is None or provider is None:
            raise StorageError("denied")
        authority = StorageAuthority(
            self._gate,
            scope,
            self._capture,
            spec,
            profile_revision(provider.profile),
            assigned,
        )
        return provider.bind(authority)


class TransferStores:
    """The stores of one transfer. Only the host has this: it alone writes assigned objects."""

    def __init__(self, stores: StorageWiring, scope: ExecutionScope) -> None:
        self._stores, self._scope = stores, scope

    def open(self, resource: str, assigned: bool) -> tuple[ObjectStore, Absent | Any]:
        """The store, and the condition an upload to it is written with."""
        store = self._stores.build(self._scope, resource, assigned=assigned)
        if not assigned:
            return store, Absent()
        return store, self._stores.create_condition(resource)


class _Owner(Protocol):
    stores: StorageWiring
    people: PeopleWiring
    tables: BatchTablesWiring
    directory: DirectoryWiring
    invitations: InvitationsWiring
    executables: ExecutablesWiring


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

    async def person(self, subject: str) -> Person | None:
        return await self._owner.people.person(self._scope, subject)

    def assigned(self, resource: str) -> AssignedObjects:
        """Objects uploaded under an id the host assigned, by that id. They cannot be written
        here, and `storage` cannot reach them."""
        if self._closed:
            raise StorageError("denied")
        return self._once(
            f"storage:assigned:{resource}",
            lambda scope: AssignedObjects(
                self._owner.stores.build(scope, resource, assigned=True)
            ),
        )

    def batch_tables(self) -> BatchTables:
        return self._once("batch_tables", self._owner.tables.build)

    def directory(self) -> IdentityDirectory:
        return self._once("directory", self._owner.directory.build)

    def invitations(self) -> Invitations:
        return self._once("invitations", self._owner.invitations.build)

    def executables(self) -> Executables:
        return self._once("executables", self._owner.executables.build)

    async def aclose(self) -> None:
        """Close every store this scope opened. A provider allows a limited number of open
        stores, so one that stays open takes a place until the host restarts. A store that
        fails to close is logged and changes nothing: the caller's outcome already stands."""
        self._closed = True
        for name, client in self._made.items():
            if not name.startswith("storage:"):
                continue
            try:
                await cast(ObjectStore | AssignedObjects, client).aclose()
            except Exception:
                LOG.warning("capability.storage outcome=close_failed")
