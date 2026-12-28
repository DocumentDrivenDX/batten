from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.browser import SourceBinding
from batten.capabilities import (
    BrowserBindingConfig,
    CapabilityRequirement,
    ExecutablesBindingConfig,
    GovernedBindingConfig,
    HostCapabilities,
    ModelBindingConfig,
    RealtimeBindingConfig,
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
from batten.executables import ToolBinding
from batten.governed import GovernedError
from batten.model import AliasBinding, Budget, Reply
from batten.realtime import Broker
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


@pytest.mark.parametrize(
    ("capability", "section", "name", "accessor"),
    [
        (
            "governed_data",
            {
                "required": False,
                "sources": [
                    {"id": "orders", "table": "cat.sch.orders", "access": "read"}
                ],
            },
            "orders",
            lambda ctx: ctx.catalog().source("orders"),
        ),
        (
            "model",
            {"aliases": [{"id": "summary", "required": False}]},
            "summary",
            lambda ctx: ctx.models().alias("summary"),
        ),
    ],
)
def test_whole_optional_capability_refuses_with_declared_name(
    capability: str, section: object, name: str, accessor: Callable[[Any], object]
) -> None:
    caps = HostCapabilities(
        Gate(),
        Capture(),
        {capability: section},
        unavailable={f"{capability}/{name}": "not_built"},
    )
    expected = CapabilityRefusal(capability, name, "not_built")
    assert caps.unavailable_reason(capability, name) == expected
    assert caps.unavailable_reason(capability) == expected
    with pytest.raises(CapabilityUnavailableError) as exc:
        accessor(caps.context(make_scope()))
    assert exc.value.refusal == expected


@pytest.mark.parametrize(
    ("capability", "section", "accessor"),
    [
        (
            "model",
            {
                "aliases": [
                    {"id": "summary", "required": False},
                    {"id": "chat", "required": False},
                ]
            },
            lambda ctx, name: ctx.models().alias(name),
        ),
        (
            "governed_data",
            {
                "required": False,
                "sources": [
                    {"id": "summary", "table": "cat.sch.summary", "access": "read"},
                    {"id": "chat", "table": "cat.sch.chat", "access": "read"},
                ],
            },
            lambda ctx, name: ctx.catalog().source(name),
        ),
    ],
)
def test_all_missing_optional_items_preserve_individual_refusals(
    capability: str, section: object, accessor: Callable[[Any, str], object]
) -> None:
    caps = HostCapabilities(
        Gate(),
        Capture(),
        {capability: section},
        unavailable={
            f"{capability}/summary": "not_built",
            f"{capability}/chat": "needs_databricks",
        },
    )
    assert not caps.available(capability)
    expected_refusals = []
    for name, reason in (("summary", "not_built"), ("chat", "needs_databricks")):
        expected = CapabilityRefusal(capability, name, reason)
        expected_refusals.append(expected)
        assert caps.unavailable_reason(capability, name) == expected
        with pytest.raises(CapabilityUnavailableError) as exc:
            accessor(caps.context(make_scope()), name)
        assert exc.value.refusal == expected
    assert set(caps.unavailable_capabilities()) == set(expected_refusals)


def test_required_child_overrides_optional_section_at_admission() -> None:
    settings = {
        "governed_data": {
            "required": False,
            "sources": [
                {
                    "id": "orders",
                    "table": "cat.sch.orders",
                    "access": "read",
                    "required": True,
                }
            ],
        }
    }
    assert capability_requirements(settings) == (
        CapabilityRequirement("governed_data", "orders", True),
    )
    with pytest.raises(GovernedError, match="capability_unavailable"):
        HostCapabilities(Gate(), Capture(), settings)


def test_bound_nested_requirements_are_available_by_name() -> None:
    caps = HostCapabilities(
        Gate(),
        Capture(),
        {
            "governed_data": {
                "sources": [
                    {"id": "orders", "table": "cat.sch.orders", "access": "read"}
                ]
            },
            "realtime": {
                "channels": [
                    {"id": "updates", "payload": "message", "scope": "application"}
                ]
            },
            "browser": {"formats": ["png"], "max_pages": 1, "sources": [{"id": "web"}]},
            "executables": {"tools": [{"id": "fmt", "args": [], "timeout_ms": 1000}]},
        },
        governed=GovernedBindingConfig(cast(Any, object()), cast(Any, object())),
        realtime=RealtimeBindingConfig(Broker(cast(Any, object()))),
        browser=BrowserBindingConfig({
            "web": SourceBinding(
                cast(Any, object()),
                "sandbox",
                "profile",
                "proxy",
                ("example.com",),
                "alice",
            )
        }),
        executables=ExecutablesBindingConfig({
            "fmt": ToolBinding(
                cast(Any, SimpleNamespace(network_denied=True)),
                "/bin/fmt",
                "a" * 64,
                "alice",
            )
        }),
    )
    ctx = caps.context(make_scope())
    for capability, name in (
        ("governed_data", "orders"),
        ("realtime", "updates"),
        ("browser", "web"),
        ("executables", "fmt"),
    ):
        assert caps.available(capability, name)
        assert ctx.available(capability, name)
        assert not ctx.available(capability, "unknown")
