"""Plans, approvals, receipts and the operator's deployment service (CONTRACT-010)."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol

from ._validate import validate
from ._values import (
    AssetError,
    Manifest,
    Pin,
    Ref,
    Release,
    Requirement,
    digest_of,
    source_digest,
)


@dataclass(frozen=True)
class Observed:
    digest: str
    native: str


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
    """An operator's approval of one plan hash and the kinds of change it permits."""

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

    def body(self) -> dict[str, object]:
        return {
            k: v for k, v in self.__dict__.items() if k not in {"mac", "receipt_id"}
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

    async def record(self, request_id: str, plan: str) -> None: ...

    async def settle(self, receipt: Receipt) -> None: ...


class DeploymentService:
    def __init__(
        self,
        provider: Provider,
        ledger: Ledger,
        key: bytes,
        environment: str,
        externals: Mapping[str, str] | None = None,
    ) -> None:
        self.provider, self._ledger, self._key = provider, ledger, key
        self.environment = environment
        self._externals = dict(externals or {})

    # -- support and integrity -------------------------------------------------

    def supports(self, formats: set[Pin]) -> bool:
        return all((p.id, p.version) in self.provider.formats for p in formats)

    def sign(self, receipt: Receipt) -> Receipt:
        mac = hmac.new(self._key, digest_of(receipt.body()).encode(), "sha256")
        identity = hashlib.sha256(mac.digest()).hexdigest()
        return replace(receipt, mac=mac.hexdigest(), receipt_id=identity)

    def verify(self, receipt: Receipt) -> bool:
        mac = hmac.new(self._key, digest_of(receipt.body()).encode(), "sha256")
        return hmac.compare_digest(mac.hexdigest(), receipt.mac)

    def external(self, release: Ref, output: str) -> str | None:
        return self._externals.get(f"{release.id}/{output}")

    # -- plan ---------------------------------------------------------------------

    async def plan(
        self,
        manifest: Manifest,
        inventory: Mapping[str, str],
        releases: Mapping[str, Release] | None = None,
    ) -> Plan:
        """Read-only: validate, then compare each package with what is deployed."""
        order = validate(manifest, inventory, releases)
        formats = {p.format for p in manifest.packages}
        if not self.supports(formats):
            raise AssetError("asset_unsupported", "format")
        for need in manifest.requirements:
            link = need.source
            if need.required and link.kind == "external" and link.release:
                if self.external(link.release, link.output) is None:
                    raise AssetError("dependency_unavailable", need.id)
        by_id = {p.id: p for p in manifest.packages}
        changes: list[Change] = []
        for name in order:
            digest = source_digest(by_id[name])
            seen = await self.provider.observe(name)
            action = (
                "create"
                if seen is None
                else "none"
                if seen.digest == digest
                else "update"
            )
            changes.append(Change(name, action, digest))
        bindings = digest_of(sorted(self._externals.items()))
        revision = await self.provider.revision()
        identity = [
            manifest.digest,
            self.provider.name,
            self.environment,
            bindings,
            revision,
            [(c.package, c.action, c.digest) for c in changes],
        ]
        return Plan(
            manifest.digest,
            self.provider.name,
            self.environment,
            bindings,
            revision,
            tuple(changes),
            digest_of(identity),
        )

    # -- apply and recover --------------------------------------------------------

    def _receipt(
        self,
        request_id: str,
        previous: str,
        plan: Plan,
        status: str,
        found: Mapping[str, str],
        context: Context,
    ) -> Receipt:
        intended = {c.package: c.digest for c in plan.changes}
        return self.sign(
            Receipt(
                "",
                request_id,
                previous,
                plan.manifest,
                plan.hash,
                plan.provider,
                plan.environment,
                status,
                intended,
                dict(found),
                context.initiator,
                context.deployer,
            )
        )

    async def apply(
        self,
        manifest: Manifest,
        inventory: Mapping[str, str],
        artifacts: Mapping[str, bytes],
        approval: Approval,
        request_id: str,
        context: Context,
        releases: Mapping[str, Release] | None = None,
    ) -> Receipt:
        """Apply an approved plan exactly once per `request_id`."""
        if not context.may_apply:
            raise AssetError("asset_denied")
        plan = await self.plan(manifest, inventory, releases)
        earlier = await self._ledger.find(request_id)
        if earlier is not None:
            return await self._again(earlier, approval, manifest, context, request_id)
        if approval.plan != plan.hash:
            raise AssetError("deployment_stale")
        if not {c.action for c in plan.changes} - {"none"} <= approval.permitted:
            raise AssetError("asset_denied", "change kind")
        await self._ledger.record(request_id, plan.hash)
        return await self._effects(manifest, artifacts, request_id, "", plan, context)

    async def _again(
        self,
        earlier: tuple[str, Receipt | None],
        approval: Approval,
        manifest: Manifest,
        context: Context,
        request_id: str,
    ) -> Receipt:
        planned, receipt = earlier
        if approval.plan != planned:
            raise AssetError("asset_invalid", "request reused with another plan")
        if receipt is None:
            raise AssetError("deployment_unsettled", request_id)
        if receipt.status == "unsettled":
            return await self.recover(receipt, manifest, context)
        return receipt

    async def _effects(
        self,
        manifest: Manifest,
        artifacts: Mapping[str, bytes],
        request_id: str,
        previous: str,
        plan: Plan,
        context: Context,
    ) -> Receipt:
        by_id = {p.id: p for p in manifest.packages}
        found: dict[str, str] = {}
        failed = False
        for change in plan.changes:
            if change.action == "none":
                seen = await self.provider.observe(change.package)
                found[change.package] = seen.native if seen else ""
                continue
            files = {s.id: artifacts[s.id] for s in by_id[change.package].sources}
            try:
                found[change.package] = await self.provider.deploy(
                    change.package, change.digest, files
                )
            except Exception:
                failed = True
                break
        status = "unsettled" if failed else "applied"
        receipt = self._receipt(request_id, previous, plan, status, found, context)
        await self._ledger.settle(receipt)
        if failed:
            raise AssetError("deployment_unsettled", request_id)
        return receipt

    async def recover(
        self, receipt: Receipt, manifest: Manifest, context: Context
    ) -> Receipt:
        """Read-only reconciliation: observe each intended package and record the result."""
        if not self.verify(receipt) or receipt.manifest != manifest.digest:
            raise AssetError("asset_invalid", "receipt")
        found: dict[str, str] = {}
        for name, digest in receipt.intended.items():
            seen = await self.provider.observe(name)
            if seen is not None and seen.digest == digest:
                found[name] = seen.native
        status = "applied" if found.keys() == receipt.intended.keys() else "unsettled"
        fresh = self.sign(
            replace(
                receipt,
                previous=receipt.receipt_id,
                status=status,
                packages=found,
                initiator=context.initiator,
                deployer=context.deployer,
            )
        )
        await self._ledger.settle(fresh)
        return fresh

    # -- inspect --------------------------------------------------------------------

    async def inspect(self, receipt: Receipt, manifest: Manifest) -> Assessment:
        """Recheck contracts, readiness, grants and ownership now; no mutation."""
        if not self.verify(receipt) or receipt.manifest != manifest.digest:
            raise AssetError("asset_invalid", "receipt")
        if (
            receipt.provider != self.provider.name
            or receipt.environment != self.environment
        ):
            raise AssetError("deployment_stale", "environment")
        outputs = [await self._resolve(need, receipt) for need in manifest.requirements]
        required = {n.id for n in manifest.requirements if n.required}
        good = all(o.state == "ready" for o in outputs if o.requirement in required)
        return Assessment(tuple(outputs), good)

    async def _resolve(self, need: Requirement, receipt: Receipt) -> Resolved:
        ref = await self._native(need, receipt)
        if not ref:
            return Resolved(need.id, "not_ready" if need.required else "inactive")
        if not await self.provider.ready(ref, need.readiness.predicates):
            return Resolved(need.id, "not_ready" if need.required else "inactive")
        if not await self.provider.permits(ref, need.access):
            return Resolved(need.id, "denied")
        return Resolved(need.id, "ready", ref)

    async def _native(self, need: Requirement, receipt: Receipt) -> str:
        link = need.source
        if link.kind == "external":
            return (
                (self.external(link.release, link.output) or "") if link.release else ""
            )
        seen = await self.provider.observe(link.package)
        expected = receipt.packages.get(link.package, "")
        if seen is None or not expected or seen.native != expected:
            return ""
        return seen.native
