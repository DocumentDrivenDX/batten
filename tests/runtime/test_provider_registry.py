from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any, cast

import pytest
from batten.capabilities import (
    PROVIDER_SCOPES,
    RIGHTS_MODES,
    ProviderDescriptor,
    ProviderEntry,
    ProviderRegistry,
    ProviderRegistryError,
)
from batten.contracts import (
    UNAVAILABLE_REASONS,
    CapabilityRefusal,
    CapabilityUnavailableError,
    outcome_of,
)


def make_descriptor(
    provider_id: str = "batten.model.cloudflare",
    interface: str = "batten.model",
    majors: tuple[int, ...] = (1,),
    rights: str = "application",
    *,
    features: frozenset[str] = frozenset(),
    settings: frozenset[str] = frozenset(),
    secrets: frozenset[str] = frozenset(),
    addresses: tuple[str, ...] = (),
    scope: str = "hosted",
    requires_databricks: bool = False,
    requires_person_in_databricks: bool = False,
) -> ProviderDescriptor:
    return ProviderDescriptor(
        id=provider_id,
        interface=interface,
        majors=majors,
        rights=rights,
        features=features,
        settings=settings,
        secrets=secrets,
        addresses=addresses,
        scope=scope,
        requires_databricks=requires_databricks,
        requires_person_in_databricks=requires_person_in_databricks,
    )


def test_unavailable_reasons_is_the_exact_closed_set() -> None:
    assert UNAVAILABLE_REASONS == frozenset({
        "needs_databricks",
        "needs_person_in_databricks",
        "no_provider_configured",
        "not_built",
        "system_not_supported",
    })
    assert RIGHTS_MODES == frozenset({"application", "person", "both", "none"})
    assert PROVIDER_SCOPES == frozenset({"hosted", "local_only", "test_only"})


def test_capability_refusal_and_error_validate_closed_reasons() -> None:
    for reason in sorted(UNAVAILABLE_REASONS):
        refusal = CapabilityRefusal("model", "summary", reason)
        assert refusal.code == "capability_unavailable"
        assert (refusal.capability, refusal.name, refusal.reason) == (
            "model",
            "summary",
            reason,
        )
        err = CapabilityUnavailableError("model", "summary", reason)
        assert err.code == "capability_unavailable"
        assert err.capability == "model"
        assert err.name == "summary"
        assert err.reason == reason
        assert err.refusal == refusal
        assert "summary" in str(err)
        assert reason in str(err)
        assert outcome_of(err) == "capability_unavailable"

    with pytest.raises(ValueError, match="unknown capability unavailability reason"):
        CapabilityRefusal("model", "summary", "invented_reason")
    with pytest.raises(ValueError, match="unknown capability unavailability reason"):
        CapabilityUnavailableError("model", "summary", "fallback")
    with pytest.raises(ValueError, match="capability id"):
        CapabilityRefusal("", "summary", "not_built")
    with pytest.raises(ValueError, match="requirement name"):
        CapabilityRefusal("model", "", "not_built")
    with pytest.raises(ValueError, match="capability_unavailable"):
        CapabilityRefusal("model", "summary", "not_built", code="unavailable")


def test_provider_descriptor_is_immutable_and_self_describing() -> None:
    desc = make_descriptor(
        features=frozenset({"streaming", "tools"}),
        settings=frozenset({"endpoint"}),
        secrets=frozenset({"api-key"}),
        addresses=("https://gateway.example.invalid",),
    )
    assert desc.supports_major(1)
    assert not desc.supports_major(2)
    assert not desc.supports_major(True)
    assert desc.supports_feature("streaming")
    assert not desc.supports_feature("structured")
    assert not desc.is_local_or_test()
    with pytest.raises(FrozenInstanceError):
        setattr(desc, "rights", "person")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"provider_id": ""},
        {"provider_id": "Bad-Name"},
        {"interface": "Not Valid"},
        {"majors": ()},
        {"majors": (0,)},
        {"majors": (True,)},
        {"majors": (1, 1)},
        {"majors": [1]},
        {"rights": "superuser"},
        {"features": {"streaming"}},
        {"features": frozenset({""})},
        {"settings": frozenset({1})},
        {"secrets": frozenset({""})},
        {"addresses": ("",)},
        {"addresses": ["https://example.invalid"]},
        {"scope": "embedded"},
        {"requires_databricks": "yes"},
        {"requires_person_in_databricks": 1},
    ],
)
def test_provider_descriptor_rejects_invalid_fields(kwargs: dict[str, object]) -> None:
    with pytest.raises(ProviderRegistryError) as exc:
        make_descriptor(**cast(dict[str, Any], kwargs))
    assert exc.value.code == "invalid_provider"


def test_provider_entry_and_registry_never_invoke_factories() -> None:
    called = False

    def factory() -> object:
        nonlocal called
        called = True
        return object()

    desc = make_descriptor()
    entry = ProviderEntry(desc, factory)
    registry = ProviderRegistry([entry])
    assert desc.id in registry
    assert len(registry) == 1
    assert registry.get(desc.id) == desc
    assert registry.get("batten.missing") is None
    assert registry.require(desc.id) == desc
    assert registry.entry(desc.id) == entry
    assert registry.descriptors() == (desc,)
    assert not called

    with pytest.raises(ProviderRegistryError) as exc:
        ProviderEntry(cast(Any, "not-a-descriptor"))
    assert exc.value.code == "invalid_provider"
    with pytest.raises(ProviderRegistryError) as exc:
        ProviderEntry(desc, factory=cast(Any, "not-callable"))
    assert exc.value.code == "invalid_provider"
    with pytest.raises(ProviderRegistryError) as exc:
        registry.register(entry, factory=factory)
    assert exc.value.code == "invalid_provider"
    with pytest.raises(ProviderRegistryError) as exc:
        registry.register(cast(Any, "invalid"))
    assert exc.value.code == "invalid_provider"


def test_registry_refuses_duplicate_and_unknown_providers() -> None:
    desc = make_descriptor("batten.model.a")
    registry = ProviderRegistry([desc])
    with pytest.raises(ProviderRegistryError) as dup:
        registry.register(make_descriptor("batten.model.a"))
    assert dup.value.code == "duplicate_provider"
    with pytest.raises(ProviderRegistryError) as unknown:
        registry.require("batten.model.missing")
    assert unknown.value.code == "unknown_provider"
    with pytest.raises(ProviderRegistryError) as unknown_entry:
        registry.entry("batten.model.missing")
    assert unknown_entry.value.code == "unknown_provider"


def test_registry_queries_by_interface_and_feature_not_provider_name() -> None:
    first = make_descriptor(
        "batten.storage.s3",
        "batten.storage.objects",
        majors=(1,),
        features=frozenset({"create_only", "multipart"}),
    )
    second = make_descriptor(
        "batten.storage.local",
        "batten.storage.objects",
        majors=(1,),
        features=frozenset({"create_only"}),
        scope="local_only",
    )
    third = make_descriptor(
        "batten.storage.v2",
        "batten.storage.objects",
        majors=(2,),
        features=frozenset({"create_only"}),
    )
    registry = ProviderRegistry([third, second, first])
    assert registry.has_feature(first.id, "multipart")
    assert not registry.has_feature(second.id, "multipart")
    assert registry.for_interface("batten.storage.objects", 1) == (second, first)
    assert registry.for_interface("batten.storage.objects", 1, hosted=True) == (first,)
    assert registry.for_interface(
        "batten.storage.objects",
        1,
        features=frozenset({"multipart"}),
        hosted=True,
    ) == (first,)
    assert registry.for_interface("batten.storage.objects", 2) == (third,)
    with pytest.raises(ProviderRegistryError) as exc:
        registry.for_interface("", 1)
    assert exc.value.code == "invalid_provider"
    with pytest.raises(ProviderRegistryError) as exc:
        registry.for_interface("batten.storage.objects", 0)
    assert exc.value.code == "invalid_provider"


def test_registry_resolution_handles_ambiguity_and_incompatibility() -> None:
    one = make_descriptor(
        "batten.model.one", "batten.model", majors=(1,), features=frozenset({"tools"})
    )
    two = make_descriptor("batten.model.two", "batten.model", majors=(1,))
    registry = ProviderRegistry([one, two])

    assert registry.resolve("batten.model", 1, provider_id=one.id).descriptor == one
    assert (
        registry.resolve(
            "batten.model", 1, required_features=frozenset({"tools"}), hosted=False
        ).descriptor
        == one
    )
    with pytest.raises(ProviderRegistryError) as amb:
        registry.resolve("batten.model", 1, hosted=False)
    assert amb.value.code == "provider_ambiguous"
    with pytest.raises(ProviderRegistryError) as incompat_major:
        registry.resolve("batten.model", 2, provider_id=one.id)
    assert incompat_major.value.code == "capability_incompatible"
    with pytest.raises(ProviderRegistryError) as incompat_feat:
        registry.resolve(
            "batten.model",
            1,
            provider_id=two.id,
            required_features=frozenset({"tools"}),
        )
    assert incompat_feat.value.code == "capability_incompatible"
    with pytest.raises(ProviderRegistryError) as incompat_iface:
        registry.resolve("batten.storage.objects", 1, provider_id=one.id)
    assert incompat_iface.value.code == "capability_incompatible"
    with pytest.raises(ProviderRegistryError) as unknown:
        registry.resolve("batten.model", 1, provider_id="batten.model.none")
    assert unknown.value.code == "unknown_provider"


def test_hosted_resolution_never_falls_back_to_local_or_test_providers() -> None:
    local_only = make_descriptor(
        "batten.governed.sqlite",
        "batten.governed",
        majors=(1,),
        scope="local_only",
    )
    test_only = make_descriptor(
        "batten.model.fake",
        "batten.model",
        majors=(1,),
        scope="test_only",
    )
    registry = ProviderRegistry([local_only, test_only])

    with pytest.raises(CapabilityUnavailableError) as gov_err:
        registry.resolve(
            "batten.governed",
            1,
            hosted=True,
            requirement_name="orders",
        )
    assert gov_err.value.code == "capability_unavailable"
    assert gov_err.value.reason == "no_provider_configured"
    assert gov_err.value.name == "orders"

    with pytest.raises(ProviderRegistryError) as refused_local:
        registry.resolve("batten.governed", 1, provider_id=local_only.id, hosted=True)
    assert refused_local.value.code == "provider_refused"

    with pytest.raises(ProviderRegistryError) as refused_test:
        registry.resolve("batten.model", 1, provider_id=test_only.id, hosted=True)
    assert refused_test.value.code == "provider_refused"

    assert registry.resolve("batten.governed", 1, hosted=False).descriptor == local_only
    assert registry.resolve("batten.model", 1, hosted=False).descriptor == test_only


def test_databricks_reasons_are_reported_precisely() -> None:
    db_only = make_descriptor(
        "batten.platform.databricks",
        "batten.platform.assets",
        majors=(1,),
        requires_databricks=True,
    )
    person_db = make_descriptor(
        "batten.governed.databricks",
        "batten.governed",
        majors=(1,),
        rights="person",
        requires_databricks=True,
        requires_person_in_databricks=True,
    )
    registry = ProviderRegistry([db_only, person_db])

    with pytest.raises(CapabilityUnavailableError) as exc1:
        registry.resolve(
            "batten.platform.assets",
            1,
            provider_id=db_only.id,
            hosted=True,
            requirement_name="bundles",
        )
    assert exc1.value.reason == "needs_databricks"
    assert exc1.value.name == "bundles"
    assert (
        registry.resolve(
            "batten.platform.assets",
            1,
            provider_id=db_only.id,
            hosted=True,
            allow_databricks=True,
        ).descriptor
        == db_only
    )

    with pytest.raises(CapabilityUnavailableError) as exc2:
        registry.resolve(
            "batten.governed",
            1,
            provider_id=person_db.id,
            hosted=True,
            allow_databricks=True,
            allow_person_in_databricks=False,
            requirement_name="ledger",
        )
    assert exc2.value.reason == "needs_person_in_databricks"
    assert exc2.value.name == "ledger"

    with pytest.raises(CapabilityUnavailableError) as exc3:
        registry.resolve(
            "batten.governed",
            1,
            provider_id=person_db.id,
            hosted=True,
            allow_databricks=True,
            allow_person_in_databricks=False,
            requirement_name="ledger",
        )
    assert exc3.value.reason == "needs_person_in_databricks"
    assert (
        registry.resolve(
            "batten.governed",
            1,
            provider_id=person_db.id,
            hosted=True,
            allow_databricks=True,
            allow_person_in_databricks=True,
        ).descriptor
        == person_db
    )


def test_hosted_resolution_requires_explicit_provider_even_when_unique() -> None:
    desc = make_descriptor()
    registry = ProviderRegistry([desc])
    assert registry.for_interface(desc.interface, 1, hosted=True) == (desc,)
    with pytest.raises(CapabilityUnavailableError) as exc:
        registry.resolve(desc.interface, 1, requirement_name="summary")
    assert exc.value.refusal == CapabilityRefusal(
        desc.interface, "summary", "no_provider_configured"
    )
    assert registry.resolve(desc.interface, 1, provider_id=desc.id).descriptor == desc
