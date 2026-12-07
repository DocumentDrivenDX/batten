"""The host-document binding that lets the host build durable stores in a schema of the
application's own database. The operator approves the sharing by pinning the document."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

STORES_PROVIDER = "batten.postgres.stores"
STORES_REQUIREMENT = "capability-state"
STORE_COMPONENTS = (
    "permissions",
    "services",
    "platform",
    "messaging",
    "graph",
    "notify",
    "realtime",
    "vector",
)
STORE_SCHEMA = re.compile(r"[a-z][a-z0-9_]{0,40}")
RESERVED_SCHEMAS = frozenset({"app_data", "batten_guard", "public"})
BINDING_FIELDS = {
    "consumer",
    "requirement",
    "provider",
    "placement",
    "ownership",
    "resource",
    "settings",
}
SETTING_FIELDS = {"schema", "components", "sharesApplicationData"}


@dataclass(frozen=True)
class StoresPlan:
    """The schema and components the stores binding declares."""

    schema: str
    components: tuple[str, ...]


def stores_plan(
    bindings: list[Any], consumer: dict[str, str], resource: str
) -> StoresPlan | None:
    """The stores binding: allowed once, after the other bindings, and only for the
    application's own database. `sharesApplicationData` is the operator's explicit approval
    to keep Batten's state in a schema of that database."""
    if not bindings:
        return None
    if len(bindings) != 1:
        raise ValueError("unsupported stores binding")
    binding = bindings[0]
    settings = binding.get("settings") if isinstance(binding, dict) else None
    if (
        not isinstance(binding, dict)
        or not isinstance(settings, dict)
        or set(binding) != BINDING_FIELDS
        or set(settings) != SETTING_FIELDS
    ):
        raise ValueError("unsupported stores binding")
    schema, components = settings["schema"], settings["components"]
    if (
        binding
        != {
            "consumer": consumer,
            "requirement": STORES_REQUIREMENT,
            "provider": STORES_PROVIDER,
            "placement": "in-process",
            "ownership": "borrowed",
            "resource": resource,
            "settings": settings,
        }
        or settings["sharesApplicationData"] is not True
        or not isinstance(schema, str)
        or not STORE_SCHEMA.fullmatch(schema)
        or schema in RESERVED_SCHEMAS
        or schema.startswith(("pg_", "batten_guard"))
        or not isinstance(components, list)
        or not components
        or any(c not in STORE_COMPONENTS for c in components)
        or len(set(components)) != len(components)
    ):
        raise ValueError("unsupported stores binding")
    return StoresPlan(schema, tuple(components))


def check_stores(settings: Mapping[str, object], plan: StoresPlan | None) -> None:
    """A capability that keeps state in the store schema is admitted only when the stores
    binding lists its component."""
    listed = plan.components if plan is not None else ()
    if "messaging" in settings and "messaging" not in listed:
        raise ValueError("messaging requires the stores binding to list messaging")
