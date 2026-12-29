from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Literal, Protocol, runtime_checkable

from batten.contracts._audit import (
    AuditFacts,
    add_attribute,
    attribute_slots,
    audit_facts,
    audited,
    call_facts,
    check_slots,
    correlated,
    outgoing_traceparent,
    surfaced,
)
from batten.contracts._connection_routes import connection_routes_digest
from batten.contracts._effects import (
    EffectAuthority,
    outcome_of,
    recorded,
    running_authority,
)
from batten.contracts._resource import RESOURCE_SLOTS, Resource, resource_id
from batten.contracts._values import freeze_value, snapshot_transport


@dataclass(frozen=True)
class Actor:
    subject: str
    session: str | None = field(default=None, repr=False)
    kind: Literal["person", "service", "batch"] = "person"
    delegation: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class InstalledPerson:
    """An installed person on an installation with a database role per person: the permanent
    id their grants name, and the sign-in subject (`Actor.subject`) an administrator types."""

    id: str
    login: str


WORKSPACE_PERSON = "workspace-user:"
INVITED_PERSON = "invited:"
LOCAL_PERSON = "local:"
UNAVAILABLE_REASONS = frozenset({
    "needs_databricks",
    "needs_person_in_databricks",
    "no_provider_configured",
    "not_built",
    "system_not_supported",
})


@dataclass(frozen=True)
class CapabilityRefusal:
    """Named refusal for an unavailable capability requirement (SD-047, SD-048)."""

    capability: str
    name: str
    reason: str
    code: str = "capability_unavailable"

    def __post_init__(self) -> None:
        if type(self.capability) is not str or not self.capability:
            raise ValueError("capability refusal requires a capability id")
        if type(self.name) is not str or not self.name:
            raise ValueError("capability refusal requires a requirement name")
        if type(self.reason) is not str or self.reason not in UNAVAILABLE_REASONS:
            raise ValueError("unknown capability unavailability reason")
        if self.code != "capability_unavailable":
            raise ValueError("capability refusal code must be capability_unavailable")


class CapabilityUnavailableError(RuntimeError):
    """Raised when an unavailable optional capability is used at runtime (SD-047)."""

    def __init__(self, capability: str, name: str, reason: str) -> None:
        refusal = CapabilityRefusal(capability, name, reason)
        super().__init__(
            f"{refusal.code}: {refusal.capability}/{refusal.name} ({refusal.reason})"
        )
        self.code = refusal.code
        self.capability = refusal.capability
        self.name = refusal.name
        self.reason = refusal.reason
        self.refusal = refusal


@dataclass(frozen=True)
class ArtifactRef:
    id: str
    digest: str


@dataclass(frozen=True)
class Operation:
    id: str
    mutation: bool
    selection_kinds: tuple[str, ...] = ()
    attributes: tuple[tuple[str, str], ...] = ()
    timeout_seconds: float | None = None
    resource: Resource | None = None
    person_only: bool = False

    def __post_init__(self) -> None:
        check_slots(self.attributes)
        if self.resource is not None and self.selection_kinds:
            raise ValueError("an operation with a resource takes no selection")
        if self.person_only and self.selection_kinds:
            raise ValueError("a person-only operation takes no selection")
        if self.resource is not None and any(
            name in RESOURCE_SLOTS for name, _ in self.attributes
        ):
            raise ValueError("an audit attribute has the name of a resource fact")


@dataclass(frozen=True)
class SelectedKey:
    record: tuple[str, str]
    key_id: str
    components: tuple[Mapping[str, object], ...]

    def __post_init__(self) -> None:
        if (
            type(self.record) is not tuple
            or len(self.record) != 2
            or any(type(part) is not str or not part for part in self.record)
            or type(self.key_id) is not str
            or not self.key_id
        ):
            raise ValueError("selected key requires exact Record and Key identity")
        budget = [4096]
        components = tuple(freeze_value(item, budget) for item in self.components)
        if not all(isinstance(item, Mapping) for item in components):
            raise ValueError("selected key components require tagged mappings")
        object.__setattr__(self, "components", components)


@dataclass(frozen=True)
class Selection:
    kind: Literal["get_many", "connection", "related_many"]
    fields: tuple[tuple[str, str], ...] = ()
    keys: tuple[SelectedKey, ...] = ()
    parents: tuple[SelectedKey, ...] = ()
    target: tuple[str, str] | None = None
    first: int | None = None
    after: str | None = None


@dataclass(frozen=True)
class SelectedCallSpec:
    call: OperationCall
    selection: Selection

    def __post_init__(self) -> None:
        if (
            type(self.call) is not OperationCall
            or type(self.selection) is not Selection
        ):
            raise ValueError("selected call spec requires contract values")
        call = self.call.snapshot()
        selection = self.selection
        if type(selection.fields) is not tuple or any(
            type(field) is not tuple
            or len(field) != 2
            or any(type(part) is not str or not part for part in field)
            for field in selection.fields
        ):
            raise ValueError("selected fields require immutable references")
        if len(selection.fields) > 1024:
            raise ValueError("selected fields exceed limits")
        if (
            type(selection.kind) is not str
            or (selection.first is not None and type(selection.first) is not int)
            or (selection.after is not None and type(selection.after) is not str)
        ):
            raise ValueError("selected call requires immutable selection values")
        if type(selection.keys) is not tuple or type(selection.parents) is not tuple:
            raise ValueError("selected keys require immutable tuples")
        if len(selection.keys) + len(selection.parents) > 4096:
            raise ValueError("selected keys exceed limits")
        keys = tuple(
            SelectedKey(key.record, key.key_id, key.components)
            for key in selection.keys
            if type(key) is SelectedKey
        )
        parents = tuple(
            SelectedKey(key.record, key.key_id, key.components)
            for key in selection.parents
            if type(key) is SelectedKey
        )
        if len(keys) != len(selection.keys) or len(parents) != len(selection.parents):
            raise ValueError("selected keys require contract values")
        target = (
            None
            if selection.target is None
            else tuple(selection.target)
            if type(selection.target) is tuple
            else selection.target
        )
        if target is not None and (
            type(target) is not tuple
            or len(target) != 2
            or any(type(part) is not str or not part for part in target)
        ):
            raise ValueError("selected target requires an immutable reference")
        object.__setattr__(self, "call", call)
        object.__setattr__(
            self,
            "selection",
            Selection(
                selection.kind,
                tuple(tuple(field) for field in selection.fields),
                keys,
                parents,
                target,
                selection.first,
                selection.after,
            ),
        )


@dataclass(frozen=True)
class ExecutionScope:
    application: ArtifactRef
    principal: Actor
    request_id: str
    deadline_monotonic: float
    lease_id: str
    api_digest: str | None = None
    consistency: str | None = None


@dataclass(frozen=True)
class OperationCall:
    operation: str
    inputs: Mapping[str, object]
    actor: Actor
    key: str | None = None
    phase: str = "invoke"
    scope: ExecutionScope | None = None
    confirmation: str | None = None
    issued_at: str | None = None
    cursor: str | None = None
    presence: Mapping[str, object] | None = field(default=None, repr=False)
    person_id: str | None = field(default=None, repr=False)

    def snapshot(self) -> OperationCall:
        return replace(self, inputs=snapshot_transport(self.inputs, SelectedKey))


@dataclass(frozen=True)
class OperationOutcome:
    status: str
    invocation: str
    result: Mapping[str, object]
    code: str | None = None


class SelectedRequestError(RuntimeError):
    def __init__(self, status: str, code: str | None):
        super().__init__("selected request failed")
        self.status, self.code = status, code


class Identity(Protocol):
    async def check(self, actor: Actor, operation: str) -> bool: ...


@runtime_checkable
class StandingIdentity(Identity, Protocol):
    async def still_admitted(self, actor: Actor) -> bool: ...


@runtime_checkable
class PersonIdentity(Identity, Protocol):
    def permanent_id(self, actor: Actor) -> str | None: ...


class PresenceVerifier(Protocol):
    """Admits a person-only call (CONTRACT-037): `None`, or the refusal code."""

    async def verify(self, call: OperationCall) -> str | None: ...


class Observations(Protocol):
    def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AbstractAsyncContextManager[None]: ...
    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None: ...


class Execution(Protocol):
    async def prepare(self) -> None: ...
    async def invoke(self, call: OperationCall) -> OperationOutcome: ...
    async def aclose(self) -> None: ...


@runtime_checkable
class SelectedExecution(Protocol):
    async def invoke_selected(
        self, call: OperationCall, selection: Selection
    ) -> OperationOutcome: ...


@runtime_checkable
class RequestScopedSelectedExecution(SelectedExecution, Protocol):
    def capabilities(self) -> Mapping[str, str]: ...
    def open_request(
        self, scope: ExecutionScope
    ) -> AbstractAsyncContextManager[None]: ...


@runtime_checkable
class PreparedSelectedExecution(RequestScopedSelectedExecution, Protocol):
    def prepare_selected(
        self, scope: ExecutionScope, calls: tuple[SelectedCallSpec, ...]
    ) -> object: ...
    def open_prepared_request(
        self, scope: ExecutionScope, prepared: object
    ) -> AbstractAsyncContextManager[None]: ...


@dataclass(frozen=True)
class HostConfig:
    artifact: ArtifactRef
    operations: tuple[Operation, ...]
    max_concurrency: int
    timeout_seconds: float
    selected_capabilities: Mapping[str, str] = field(
        default_factory=lambda: dict[str, str]()
    )
    max_operation_seconds: float | None = None
    max_job_seconds: float | None = None

    def __post_init__(self) -> None:
        values = dict(self.selected_capabilities)
        if any(
            type(key) is not str or type(value) is not str
            for key, value in values.items()
        ):
            raise ValueError("selected capability pins require strings")
        object.__setattr__(self, "selected_capabilities", MappingProxyType(values))


@dataclass(frozen=True)
class HostServices:
    identity: Identity
    observations: Observations
    execution: Execution
    ownership: str = "borrowed"
    monotonic: Callable[[], float] = field(default=time.monotonic, repr=False)
    presence: PresenceVerifier | None = None


@dataclass(frozen=True)
class ShutdownReport:
    state: str
    retained_resources: tuple[str, ...]
    outcomes: tuple[str, ...]


__all__ = [
    "Actor",
    "CapabilityRefusal",
    "CapabilityUnavailableError",
    "INVITED_PERSON",
    "InstalledPerson",
    "LOCAL_PERSON",
    "UNAVAILABLE_REASONS",
    "WORKSPACE_PERSON",
    "ArtifactRef",
    "AuditFacts",
    "EffectAuthority",
    "Execution",
    "ExecutionScope",
    "HostConfig",
    "HostServices",
    "Identity",
    "StandingIdentity",
    "Observations",
    "Operation",
    "OperationCall",
    "OperationOutcome",
    "PersonIdentity",
    "PreparedSelectedExecution",
    "PresenceVerifier",
    "RequestScopedSelectedExecution",
    "Resource",
    "SelectedExecution",
    "SelectedKey",
    "SelectedCallSpec",
    "SelectedRequestError",
    "attribute_slots",
    "add_attribute",
    "audit_facts",
    "audited",
    "call_facts",
    "connection_routes_digest",
    "correlated",
    "surfaced",
    "outcome_of",
    "outgoing_traceparent",
    "recorded",
    "running_authority",
    "resource_id",
    "Selection",
    "ShutdownReport",
]
