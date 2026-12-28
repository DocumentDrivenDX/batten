from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from batten.capabilities import HostCapabilities
from batten.contracts import CapabilityRefusal, CapabilityUnavailableError
from test_capability_optionality import Capture, Gate, make_scope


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
