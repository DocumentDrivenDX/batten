from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.capabilities import (
    CapabilityRequirement,
    HostCapabilities,
    ModelBindingConfig,
    SecretsBinding,
    StorageBindingConfig,
    capability_requirements,
    permission_drafts,
)
from batten.contracts import (
    Actor,
    ArtifactRef,
    CapabilityRefusal,
    CapabilityUnavailableError,
    ExecutionScope,
)
from batten.governed import GovernedError
from batten.model import AliasBinding, Budget, Reply
from batten.secrets.cloudflare import CloudflareSecretSource
from batten.storage import Limits, ProviderProfile, StorageProvider


class Gate:
    def scope_active(self, scope: ExecutionScope) -> bool:
        return True


class Capture:
    async def capture(
        self,
        actor: Actor,
        operation: str,
        invocation: str,
        status: str,
        mutation: bool,
    ) -> None:
        pass


class FakeModelBackend:
    async def complete(self, request: object) -> Reply:
        return Reply("hello", 5, 5)


class FakeStorageProvider:
    def __init__(self) -> None:
        nums = (64 if i == 1 else 4 if i in (10, 13, 17) else 1024 for i in range(20))
        self.profile = ProviderProfile(
            frozenset(), "adapter_managed", "direct", Limits(*nums)
        )

    def bind(self, authority: object) -> object:
        return object()


def make_scope() -> ExecutionScope:
    return ExecutionScope(
        ArtifactRef("app", "digest"), Actor("alice"), "req-1", 10**9, "lease"
    )


def test_capability_requirements_default_to_required_and_respect_optional() -> None:
    settings = {
        "governed_data": {
            "required": False,
            "sources": [{"id": "orders", "table": "cat.sch.orders", "access": "read"}],
        },
        "model": {
            "aliases": [
                {"id": "chat"},
                {"id": "summary", "required": False},
            ]
        },
        "secrets": [
            {"purpose": "api", "description": "API token"},
            {"purpose": "extra", "description": "Optional token", "required": False},
        ],
    }
    reqs = {
        (r.capability, r.name): r.required for r in capability_requirements(settings)
    }
    assert reqs == {
        ("governed_data", "orders"): False,
        ("model", "chat"): True,
        ("model", "summary"): False,
        ("secrets", "api"): True,
        ("secrets", "extra"): False,
    }
    drafts = {d.key: d.required for d in permission_drafts(settings)}
    assert drafts["governed/table/orders"] is False
    assert drafts["model/alias/chat"] is True
    assert drafts["model/alias/summary"] is False
    assert drafts["secrets/use/api"] is True
    assert drafts["secrets/use/extra"] is False

    with pytest.raises(ValueError, match="capability id"):
        CapabilityRequirement("", "x")
    with pytest.raises(ValueError, match="name"):
        CapabilityRequirement("model", "")
    with pytest.raises(ValueError, match="bool"):
        CapabilityRequirement("model", "chat", required=cast(Any, "yes"))


@pytest.mark.parametrize("bad_flag", ["false", 0, None, 1])
def test_non_boolean_required_flag_is_rejected(bad_flag: object) -> None:
    with pytest.raises(ValueError, match="required flag must be a bool"):
        capability_requirements({
            "graph_data": {
                "graph": "work",
                "node_types": {"a": {}},
                "required": bad_flag,
            }
        })
    with pytest.raises(ValueError, match="required flag must be a bool"):
        HostCapabilities(
            Gate(),
            Capture(),
            {"model": {"aliases": [{"id": "chat", "required": bad_flag}]}},
        )


def test_required_missing_capability_still_refuses_admission() -> None:
    settings = {
        "governed_data": {
            "sources": [{"id": "orders", "table": "cat.sch.orders", "access": "read"}]
        }
    }
    with pytest.raises(GovernedError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), settings)


def test_invalid_unavailability_reason_refuses_construction() -> None:
    with pytest.raises(ValueError, match="unknown unavailability reason"):
        HostCapabilities(
            Gate(),
            Capture(),
            {"directory": {"read": ["self"], "required": False}},
            unavailable={"directory": "maybe_later"},
        )


@pytest.mark.parametrize(
    ("capability", "section", "accessor", "reason"),
    [
        (
            "governed_data",
            {
                "required": False,
                "sources": [
                    {"id": "orders", "table": "cat.sch.orders", "access": "read"}
                ],
            },
            lambda ctx: ctx.catalog(),
            "not_built",
        ),
        (
            "graph_data",
            {"required": False, "graph": "work", "node_types": {"person": {}}},
            lambda ctx: ctx.graph(),
            "no_provider_configured",
        ),
        (
            "ontology",
            {"required": False, "modules": ["orders"]},
            lambda ctx: ctx.ontology(),
            "no_provider_configured",
        ),
        (
            "directory",
            {"required": False, "read": ["self"]},
            lambda ctx: ctx.directory(),
            "needs_person_in_databricks",
        ),
        (
            "realtime",
            {
                "required": False,
                "channels": [{"id": "updates", "scope": "application"}],
            },
            lambda ctx: ctx.realtime(),
            "no_provider_configured",
        ),
        (
            "jobs",
            [{"id": "sync", "function": "run_sync", "required": False}],
            lambda ctx: ctx.jobs(),
            "not_built",
        ),
        (
            "vector_search",
            [
                {
                    "id": "docs",
                    "dimensions": 4,
                    "metric": "cosine",
                    "required": False,
                }
            ],
            lambda ctx: ctx.vectors(),
            "system_not_supported",
        ),
        (
            "messaging",
            [
                {
                    "resource": "events",
                    "mode": "queue",
                    "operations": ["publish"],
                    "required": False,
                }
            ],
            lambda ctx: ctx.messaging(),
            "not_built",
        ),
        (
            "connections",
            [
                {
                    "id": "crm",
                    "host": "api.example.com",
                    "methods": ["GET"],
                    "required": False,
                }
            ],
            lambda ctx: ctx.egress(),
            "no_provider_configured",
        ),
        (
            "service_binding",
            {"required": False, "consumer": "review-queue"},
            lambda ctx: ctx.services(),
            "no_provider_configured",
        ),
        (
            "browser",
            {
                "required": False,
                "formats": ["png"],
                "max_pages": 1,
                "sources": [{"id": "web", "connection": "crm"}],
            },
            lambda ctx: ctx.browser(),
            "system_not_supported",
        ),
        (
            "executables",
            {
                "required": False,
                "tools": [{"id": "fmt", "args": [], "timeout_ms": 1000}],
            },
            lambda ctx: ctx.executables(),
            "system_not_supported",
        ),
        (
            "batch_tables",
            {"required": False, "operations": ["create"]},
            lambda ctx: ctx.batch_tables(),
            "no_provider_configured",
        ),
        (
            "invitations",
            {"required": False, "roles": {}, "joined": "on_join"},
            lambda ctx: ctx.invitations(),
            "not_built",
        ),
        (
            "model",
            {"aliases": [{"id": "summary", "required": False}]},
            lambda ctx: ctx.models(),
            "no_provider_configured",
        ),
        (
            "channels",
            [
                {
                    "id": "alerts",
                    "kind": "email",
                    "templates": ["welcome"],
                    "required": False,
                }
            ],
            lambda ctx: ctx.notify(),
            "no_provider_configured",
        ),
        (
            "secrets",
            [{"purpose": "extra", "description": "Optional", "required": False}],
            lambda ctx: ctx.secrets(),
            "no_provider_configured",
        ),
        (
            "storage",
            [
                {
                    "resource": "reports",
                    "operations": ["read"],
                    "features": [],
                    "required": False,
                }
            ],
            lambda ctx: ctx.storage("reports"),
            "not_built",
        ),
        (
            "platform_assets",
            {
                "required": False,
                "kind": "platform-assets",
                "requirement": "bundles",
                "packages": [],
                "requirements": [],
            },
            lambda ctx: ctx.assets(),
            "needs_databricks",
        ),
    ],
)
def test_optional_missing_capability_gives_named_refusal_without_fallback(
    capability: str,
    section: object,
    accessor: Callable[[Any], object],
    reason: str,
) -> None:
    caps = HostCapabilities(
        Gate(),
        Capture(),
        {capability: section},
        unavailable={capability: reason},
    )
    assert not caps.available(capability)
    refusal = caps.unavailable_reason(capability)
    assert isinstance(refusal, CapabilityRefusal)
    assert refusal.code == "capability_unavailable"
    assert refusal.capability == capability
    assert refusal.reason == reason
    assert refusal in caps.unavailable_capabilities()

    ctx = caps.context(make_scope())
    assert not ctx.available(capability)
    assert ctx.unavailable_reason(capability) == refusal
    with pytest.raises(CapabilityUnavailableError) as exc:
        accessor(ctx)
    assert exc.value.code == "capability_unavailable"
    assert exc.value.capability == capability
    assert exc.value.reason == reason


async def test_optional_people_capability_refuses_on_use() -> None:
    caps = HostCapabilities(
        Gate(),
        Capture(),
        {"people": {"operations": ["read"], "required": False}},
        unavailable={"people": "needs_person_in_databricks"},
    )
    assert not caps.available("people")
    ctx = caps.context(make_scope())
    with pytest.raises(CapabilityUnavailableError) as exc:
        await ctx.person("alice")
    assert exc.value.code == "capability_unavailable"
    assert exc.value.capability == "people"
    assert exc.value.name == "people"
    assert exc.value.reason == "needs_person_in_databricks"


async def test_partial_optionality_keeps_bound_items_and_refuses_absent_optional_items() -> (
    None
):
    settings = {
        "model": {
            "aliases": [
                {"id": "chat"},
                {"id": "summary", "required": False},
            ]
        },
        "secrets": [
            {"purpose": "api", "description": "API token"},
            {"purpose": "extra", "description": "Extra token", "required": False},
        ],
        "storage": [
            {
                "resource": "docs",
                "interface": "batten.storage.objects/1",
                "operations": ["read"],
                "features": [],
                "concurrency_domain": "adapter_managed",
            },
            {
                "resource": "reports",
                "interface": "batten.storage.objects/1",
                "operations": ["read"],
                "features": [],
                "concurrency_domain": "adapter_managed",
                "required": False,
            },
        ],
    }
    caps = HostCapabilities(
        Gate(),
        Capture(),
        settings,
        model=ModelBindingConfig({
            "chat": AliasBinding("m", FakeModelBackend(), Budget(10_000, 60))
        }),
        secrets=SecretsBinding(
            {"api": "API_TOKEN"},
            CloudflareSecretSource(SimpleNamespace(API_TOKEN="tok")),
        ),
        storage=StorageBindingConfig({
            "docs": cast(StorageProvider, FakeStorageProvider())
        }),
        unavailable={
            "model/summary": "not_built",
            "secrets/extra": "no_provider_configured",
            "storage/reports": "needs_databricks",
        },
    )
    assert caps.available("model", "chat")
    assert not caps.available("model", "summary")
    assert caps.available("secrets", "api")
    assert not caps.available("secrets", "extra")
    assert caps.available("storage", "docs")
    assert not caps.available("storage", "reports")

    ctx = caps.context(make_scope())
    reply = (
        await ctx.models().alias("chat").complete([{"role": "user", "content": "hi"}])
    )
    assert reply.text == "hello"
    with pytest.raises(CapabilityUnavailableError) as model_exc:
        ctx.models().alias("summary")
    assert (
        model_exc.value.capability,
        model_exc.value.name,
        model_exc.value.reason,
    ) == (
        "model",
        "summary",
        "not_built",
    )

    secret = await ctx.secrets().resolve("api")
    assert secret.reveal() == "tok"
    with pytest.raises(CapabilityUnavailableError) as sec_exc:
        await ctx.secrets().resolve("extra")
    assert (sec_exc.value.capability, sec_exc.value.name, sec_exc.value.reason) == (
        "secrets",
        "extra",
        "no_provider_configured",
    )

    assert ctx.storage("docs") is not None
    with pytest.raises(CapabilityUnavailableError) as sto_exc:
        ctx.storage("reports")
    assert (sto_exc.value.capability, sto_exc.value.name, sto_exc.value.reason) == (
        "storage",
        "reports",
        "needs_databricks",
    )


async def test_optional_capability_works_normally_when_bound() -> None:
    caps = HostCapabilities(
        Gate(),
        Capture(),
        {"model": {"aliases": [{"id": "summary", "required": False}]}},
        model=ModelBindingConfig({
            "summary": AliasBinding("m", FakeModelBackend(), Budget(10_000, 60))
        }),
    )
    assert caps.available("model")
    assert caps.available("model", "summary")
    assert caps.unavailable_reason("model", "summary") is None
    assert caps.unavailable_capabilities() == ()
    reply = (
        await caps
        .context(make_scope())
        .models()
        .alias("summary")
        .complete([{"role": "user", "content": "hi"}])
    )
    assert reply.text == "hello"
