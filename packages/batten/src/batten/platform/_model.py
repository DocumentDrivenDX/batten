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
    phases: frozenset[str] = frozenset()


class Provider(Protocol):
    name: str
    formats: frozenset[tuple[str, str]]

    async def revision(self) -> str: ...

    async def observe(self, package: str) -> Observed | None: ...

    async def deploy(
        self, package: str, digest: str, files: Mapping[str, bytes]
    ) -> str: ...

    async def ready(self, ref: str, predicate: Ref) -> bool: ...

    async def permits(self, ref: str, access: tuple[str, ...]) -> bool: ...

    async def check(self, package: str, files: Mapping[str, bytes]) -> None: ...

    def supports_predicates(self, predicates: set[Ref]) -> bool: ...

    def output(self, native: str, output: str) -> str: ...

    def opaque(self, ref: str) -> str: ...

    async def run_phase(
        self, package: str, digest: str, phase: str, run_key: str
    ) -> str: ...


@dataclass(frozen=True)
class Context:
    initiator: str
    deployer: str = ""
    may_apply: bool = False


@dataclass(frozen=True)
class Change:
    package: str
    action: str
    digest: str
    phases: tuple[str, ...] = ()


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
    status: str
    intended: Mapping[str, str]
    packages: Mapping[str, str]
    initiator: str
    deployer: str
    mac: str = ""
    operations: Mapping[str, str] = field(default_factory=dict)
    phases: Mapping[str, str] = field(default_factory=dict)

    def body(self) -> dict[str, object]:
        skip = {"mac", "receipt_id"}
        return {
            k: v
            for k, v in self.__dict__.items()
            if k not in skip and (v or k not in {"operations", "phases"})
        }


@dataclass(frozen=True)
class Resolved:
    requirement: str
    state: str
    ref: str = ""


@dataclass(frozen=True)
class Assessment:
    outputs: tuple[Resolved, ...]
    ready: bool = False


class Ledger(Protocol):
    async def find(self, request_id: str) -> tuple[str, Receipt | None] | None: ...

    async def claim(self, request_id: str, plan: str) -> bool: ...

    async def settle(self, receipt: Receipt) -> None: ...

    async def latest(self, manifest: str, environment: str) -> Receipt | None: ...

    async def lease(self, scope: str, holder: str, seconds: float) -> bool: ...

    async def release(self, scope: str, holder: str) -> None: ...


Audit = Callable[[str, Mapping[str, str]], Awaitable[None]]
