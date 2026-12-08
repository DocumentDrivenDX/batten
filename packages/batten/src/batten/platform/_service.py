"""Plans, approvals, receipts and the operator's deployment service (CONTRACT-010)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Mapping
from dataclasses import replace

from ._model import (
    Approval,
    Assessment,
    Audit,
    Change,
    Context,
    Ledger,
    Observed,
    Plan,
    Provider,
    Receipt,
    Resolved,
)
from ._validate import validate
from ._values import (
    AssetError,
    Manifest,
    NativeUnsettled,
    Pin,
    Release,
    Requirement,
    digest_of,
    source_digest,
)


class DeploymentService:
    def __init__(
        self,
        provider: Provider,
        ledger: Ledger,
        key: bytes,
        environment: str,
        externals: Mapping[str, str] | None = None,
        audit: Audit | None = None,
        lease_seconds: float = 900.0,
    ) -> None:
        self.provider, self._ledger, self._key = provider, ledger, key
        self.environment = environment
        self._externals = dict(externals or {})
        self._audit, self._lease_seconds = audit, lease_seconds

    async def _emit(self, frame: str, **fields: str) -> None:
        """One audit frame: IDs, digests and codes only, never native IDs, hosts or content."""
        if self._audit is not None:
            await self._audit(
                f"platform:{frame}", {"environment": self.environment, **fields}
            )

    async def current(self, manifest: Manifest) -> Receipt | None:
        """The receipt of what is deployed now for this manifest (a restarted runtime's
        starting point)."""
        return await self._ledger.latest(manifest.digest, self.environment)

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
        wanted = {n.readiness.predicates for n in manifest.requirements}
        if not self.provider.supports_predicates(wanted):
            raise AssetError("asset_unsupported", "predicate")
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
            done = seen.phases if seen is not None and action == "none" else frozenset()
            pending = tuple(p for p in by_id[name].initialize if p not in done)
            changes.append(Change(name, action, digest, pending))
        bindings = digest_of(sorted(self._externals.items()))
        revision = await self.provider.revision()
        identity = [
            manifest.digest,
            self.provider.name,
            self.environment,
            bindings,
            revision,
            [
                (c.package, c.action, c.digest, *([list(c.phases)] if c.phases else []))
                for c in changes
            ],
        ]
        await self._emit("plan", manifest=manifest.digest, outcome="ok")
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
        operations: Mapping[str, str],
        phases: Mapping[str, str],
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
                operations=dict(operations),
                phases=dict(phases),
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
        """Apply an approved plan exactly once per `request_id`, as the only writer of its
        ownership scope: the lease is held from before the plan is read until after the
        receipt is written, so a competing apply sees `deployment_stale`."""
        if not context.may_apply:
            raise AssetError("asset_denied")
        holder = secrets.token_hex(8)
        scope = self.environment
        if not await self._ledger.lease(scope, holder, self._lease_seconds):
            raise AssetError("deployment_stale", "another apply holds the scope")
        code = "ok"
        try:
            return await self._locked(
                manifest, inventory, artifacts, approval, request_id, context, releases
            )
        except AssetError as error:
            code = error.code
            raise
        finally:
            await self._ledger.release(scope, holder)
            await self._emit(
                "apply",
                request=request_id,
                initiator=context.initiator,
                deployer=context.deployer,
                manifest=manifest.digest,
                outcome=code,
            )

    async def _locked(
        self,
        manifest: Manifest,
        inventory: Mapping[str, str],
        artifacts: Mapping[str, bytes],
        approval: Approval,
        request_id: str,
        context: Context,
        releases: Mapping[str, Release] | None,
    ) -> Receipt:
        earlier = await self._ledger.find(request_id)
        if earlier is None:
            # A holder whose lease lapsed may have left work half done: settle it first.
            last = await self.current(manifest)
            if last is not None and last.status == "unsettled":
                await self.recover(last, manifest, context)
        plan = await self.plan(manifest, inventory, releases)
        if earlier is not None:
            return await self._again(earlier, approval, manifest, context, request_id)
        if approval.plan != plan.hash:
            raise AssetError("deployment_stale")
        kinds = {c.action for c in plan.changes} - {"none"}
        kinds |= {"initialize"} if any(c.phases for c in plan.changes) else set()
        if not kinds <= approval.permitted:
            raise AssetError("asset_denied", "change kind")
        if not await self._ledger.claim(request_id, plan.hash):
            # Another caller reserved it between find and claim: join its outcome.
            lost = await self._ledger.find(request_id)
            if lost is None:
                raise AssetError("deployment_unsettled", request_id)
            return await self._again(lost, approval, manifest, context, request_id)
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
        files = {
            c.package: {s.id: artifacts[s.id] for s in by_id[c.package].sources}
            for c in plan.changes
            if c.action != "none"
        }
        for name, body in files.items():  # every refusal comes before the first effect
            await self.provider.check(name, body)
        found: dict[str, str] = {}
        operations: dict[str, str] = {}
        phases = {f"{c.package}/{p}": "pending" for c in plan.changes for p in c.phases}
        failed = False
        for change in plan.changes:
            try:
                if change.action == "none":
                    seen = await self.provider.observe(change.package)
                    found[change.package] = seen.native if seen else ""
                else:
                    found[change.package] = await self.provider.deploy(
                        change.package, change.digest, files[change.package]
                    )
                for phase in change.phases:
                    key = f"{change.package}/{phase}"
                    run = f"{request_id}/{key}"
                    operations[key] = await self.provider.run_phase(
                        change.package, change.digest, phase, run
                    )
                    phases[key] = "done"
                    await self._emit(
                        "phase",
                        request=request_id,
                        package=change.package,
                        phase=phase,
                        outcome="ok",
                    )
            except NativeUnsettled as error:
                failed = True
                operations[change.package] = error.operation
                break
            except Exception:
                failed = True
                break
        status = "unsettled" if failed else "applied"
        receipt = self._receipt(
            request_id, previous, plan, status, found, context, operations, phases
        )
        await self._ledger.settle(receipt)
        if failed:
            raise AssetError("deployment_unsettled", request_id)
        return receipt

    async def recover(
        self, receipt: Receipt, manifest: Manifest, context: Context
    ) -> Receipt:
        """Read-only reconciliation: observe each intended package and phase and record the
        result. It never replays a native call."""
        if not self.verify(receipt) or receipt.manifest != manifest.digest:
            raise AssetError("asset_invalid", "receipt")
        found: dict[str, str] = {}
        done: set[str] = set()
        for name, digest in receipt.intended.items():
            seen = await self.provider.observe(name)
            if seen is not None and seen.digest == digest:
                found[name] = seen.native
                done |= {f"{name}/{p}" for p in seen.phases}
        phases = {k: "done" if k in done else "pending" for k in receipt.phases}
        complete = found.keys() == receipt.intended.keys() and "pending" not in (
            phases.values()
        )
        fresh = self.sign(
            replace(
                receipt,
                previous=receipt.receipt_id,
                status="applied" if complete else "unsettled",
                packages=found,
                initiator=context.initiator,
                deployer=context.deployer,
                phases=phases,
            )
        )
        await self._ledger.settle(fresh)
        await self._emit(
            "recover",
            receipt=fresh.receipt_id,
            initiator=context.initiator,
            outcome=fresh.status,
        )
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
        return Resolved(need.id, "ready", self.provider.opaque(ref))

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
        return self.provider.output(seen.native, link.output)
