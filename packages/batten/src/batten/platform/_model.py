"""Value types and protocols of the deployment service (CONTRACT-010)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from ._values import Ref


@dataclass(frozen=True)
class Observed:
    digest: str
    native: str
    phases: frozenset[str] = frozenset()  # initialization phases done for this digest


class Provider(Protocol):
    """A native deployment target. It owns native syntax and state; Batten owns the process."""

    name: str
    formats: frozenset[tuple[str, str]]

    async def revision(self) -> str: ...

    async def observe(self, package: str) -> Observed | None: ...

    async def deploy(
        self, package: str, digest: str, files: Mapping[str, bytes]
    ) -> str:
        """Write the package; returns its native ID."""
        ...

    async def ready(self, ref: str, predicate: Ref) -> bool: ...

    async def permits(self, ref: str, access: tuple[str, ...]) -> bool: ...

    async def check(self, package: str, files: Mapping[str, bytes]) -> None:
        """Refuse unsupported native content with `AssetError` before any effect."""
        ...

    def supports_predicates(self, predicates: set[Ref]) -> bool: ...

    def output(self, native: str, output: str) -> str:
        """The reference for one output of an observed package."""
        ...

    def opaque(self, ref: str) -> str:
        """What a resolved reference shows an application."""
        ...

    async def run_phase(
        self, package: str, digest: str, phase: str, run_key: str
    ) -> str:
        """Run one initialization phase once for `run_key`; returns its native operation
        ID. Raises when the phase did not succeed."""
        ...


@dataclass(frozen=True)
class Context:
    """The verified initiator, the effective deployer and whether it may apply."""

    initiator: str
    deployer: str = ""
    may_apply: bool = False


@dataclass(frozen=True)
class Change:
    package: str
    action: str  # create | update | none
    digest: str
    phases: tuple[str, ...] = ()  # initialization phases still to run


@dataclass(frozen=True)
class Plan:
    manifest: str
    provider: str
    environment: str
    bindings: str
    revision: str
    changes: tuple[Change, ...]
    hash: str


@dataclass(frozen=True)
class Approval:
    """An operator's approval of one plan hash and the kinds of change it permits. Running
    an initialization phase is its own kind, `initialize`, never implied."""

    plan: str
    approver: str
    permitted: frozenset[str] = frozenset({"create", "update"})


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    operation_id: str
    previous: str
    manifest: str
    plan: str
    provider: str
    environment: str
    status: str  # applied | unsettled
    intended: Mapping[str, str]
    packages: Mapping[str, str]
    initiator: str
    deployer: str
    mac: str = ""
    operations: Mapping[str, str] = field(default_factory=dict)  # package -> native op
    phases: Mapping[str, str] = field(
        default_factory=dict
    )  # package/phase -> done|pending

    def body(self) -> dict[str, object]:
        """What the MAC covers. The two later fields join only when set, so receipts signed
        before they existed still verify."""
        skip = {"mac", "receipt_id"}
        return {
            k: v
            for k, v in self.__dict__.items()
            if k not in skip and (v or k not in {"operations", "phases"})
        }


@dataclass(frozen=True)
class Resolved:
    requirement: str
    state: str  # ready | inactive | not_ready | denied
    ref: str = ""


@dataclass(frozen=True)
class Assessment:
    outputs: tuple[Resolved, ...]
    ready: bool = False


class Ledger(Protocol):
    """Durable request-to-plan identity and the immutable receipts."""

    async def find(self, request_id: str) -> tuple[str, Receipt | None] | None: ...

    async def claim(self, request_id: str, plan: str) -> bool:
        """Reserve `request_id` for `plan`; true only for the caller that inserted it."""
        ...

    async def settle(self, receipt: Receipt) -> None: ...

    async def latest(self, manifest: str, environment: str) -> Receipt | None:
        """The newest receipt for the manifest in the environment, whoever wrote it."""
        ...

    async def lease(self, scope: str, holder: str, seconds: float) -> bool:
        """Take or renew the ownership scope for `holder` unless another holds it unexpired."""
        ...

    async def release(self, scope: str, holder: str) -> None: ...


Audit = Callable[[str, Mapping[str, str]], Awaitable[None]]
