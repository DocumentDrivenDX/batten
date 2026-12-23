from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import recorded

from ._resolve import Qualified, Resolution, evidence_for, resolve
from ._store import Store
from ._values import (
    Catalog,
    ServiceBinding,
    ServiceRequirement,
    ServicesError,
)


@dataclass(frozen=True)
class Operator:
    subject: str
    may_bind: bool = False


class Binder:
    def __init__(
        self, catalog: Catalog, qualified: Qualified, store: Store, deployment: str
    ) -> None:
        self._catalog, self._qualified = catalog, qualified
        self._store, self._deployment = store, deployment

    def resolve(
        self, requirement: str, visible: Callable[[str], bool] = lambda export: True
    ) -> Resolution:
        return resolve(
            self._catalog, requirement, self._qualified, self._deployment, visible
        )

    async def issue(
        self,
        requirement: str,
        resource: str,
        operator: Operator,
        visible: Callable[[str], bool] = lambda export: True,
    ) -> ServiceBinding:
        if not operator.may_bind:
            raise ServicesError("denied")
        found = self.resolve(requirement, visible)
        if found.export is None or not resource:
            raise ServicesError("service_unavailable")
        pinned = hashlib.sha256(f"{found.evidence_sha256}:{resource}".encode())
        revision = f"{found.requirement.id}@{pinned.hexdigest()[:16]}"
        binding = ServiceBinding(
            revision,
            found.requirement.requirement_id,
            found.requirement.id,
            found.export.id,
            self._deployment,
            resource,
            f"evidence/{revision}",
            found.evidence_sha256,
        )
        await self._store.issue(binding)
        return binding

    async def activate(self, binding: ServiceBinding, operator: Operator) -> None:
        if not operator.may_bind:
            raise ServicesError("denied")
        await self._store.activate(
            binding.requirement_revision, binding.id, operator.subject
        )

    async def retire(self, requirement: str, operator: Operator) -> None:
        if not operator.may_bind:
            raise ServicesError("denied")
        await self._store.retire(requirement, operator.subject)


def _unrecorded(_code: str, operation: str) -> ServicesError:
    return ServicesError("store_unavailable", operation)


class Authority(Protocol):
    async def check(self, operation: str) -> None: ...
    async def observe(self, operation: str, outcome: str, mutation: bool) -> None: ...


@dataclass(frozen=True)
class ServiceHandle:
    requirement: str
    interface: str
    export: str
    transport: str
    profile: tuple[str, str]
    resource: str


class Services:
    def __init__(
        self,
        consumer: str,
        catalog: Catalog,
        store: Store,
        deployment: str,
        admitted: Callable[[str], bool],
        grants: Callable[[str], bool],
        authority: Authority | None,
    ) -> None:
        self._consumer, self._catalog, self._store = consumer, catalog, store
        self._deployment, self._admitted, self._grants = deployment, admitted, grants
        self._authority = authority

    def _mine(self) -> dict[str, ServiceRequirement]:
        needs = self._catalog.requirements
        return {
            r.requirement_id: r
            for r in needs
            if r.application_revision == self._consumer
        }

    def requirements(self) -> tuple[str, ...]:
        return tuple(self._mine())

    async def use(self, requirement: str) -> ServiceHandle | None:
        name = f"services:use:{requirement}"
        return await recorded(
            self._authority,
            name,
            False,
            lambda: self._use(requirement),
            _unrecorded,
        )

    async def _use(self, requirement: str) -> ServiceHandle | None:
        need = self._mine().get(requirement)
        if need is None:
            raise ServicesError("service_unavailable")
        binding = await self._store.active(need.id)
        if binding is None:
            if need.required:
                raise ServicesError("service_unavailable")
            return None
        export = {e.id: e for e in self._catalog.exports}.get(binding.export_revision)
        if export is None or binding.deployment_revision != self._deployment:
            raise ServicesError("binding_stale")
        _, digest = evidence_for(self._catalog, need, export, self._deployment)
        if digest != binding.evidence_sha256 or not self._admitted(
            export.application_revision
        ):
            raise ServicesError("binding_stale")
        if not self._grants(export.id):
            raise ServicesError("denied")
        return ServiceHandle(
            need.requirement_id,
            export.interface_revision,
            export.id,
            export.transport,
            (export.profile_id, export.profile_version),
            binding.resource_binding,
        )


def create_services(
    consumer: str,
    catalog: Catalog,
    store: Store,
    deployment: str,
    admitted: Callable[[str], bool],
    grants: Callable[[str], bool],
    authority: Authority | None = None,
) -> Services:
    return Services(consumer, catalog, store, deployment, admitted, grants, authority)


class ServicesContext(Protocol):
    def services(self) -> Services: ...


def services(context: ServicesContext) -> Services:
    return context.services()
