from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from batten.realtime import Audience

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
    "settings",
    "audit",
    "model",
    "transfers",
    "identity",
    "jobs",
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
OPTIONAL_FIELDS = {"notify": "notify", "realtime": "realtime"}
AGENT = "agent"


@dataclass(frozen=True)
class StoresPlan:
    schema: str
    components: tuple[str, ...]
    notify: Mapping[str, object] | None = None
    audiences: Mapping[str, Audience] | None = None
    agent_schema: str | None = None


def stores_plan(
    bindings: list[Any], consumer: dict[str, str], resource: str
) -> StoresPlan | None:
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
        or not SETTING_FIELDS
        <= set(settings)
        <= SETTING_FIELDS | {*OPTIONAL_FIELDS, AGENT}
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
        or not _own_schema(schema)
        or not isinstance(components, list)
        or not components
        or any(c not in STORE_COMPONENTS for c in components)
        or len(set(components)) != len(components)
    ):
        raise ValueError("unsupported stores binding")
    for field, component in OPTIONAL_FIELDS.items():
        if field in settings and component not in components:
            raise ValueError(f"stores binding {field} needs the {component} component")
    notify = settings.get("notify")
    if "notify" in settings and not isinstance(notify, dict):
        raise ValueError("unsupported stores binding")
    return StoresPlan(
        schema,
        tuple(components),
        cast("Mapping[str, object] | None", notify),
        _audiences(settings["realtime"]) if "realtime" in settings else None,
        _agent_schema(settings[AGENT], schema) if AGENT in settings else None,
    )


def _own_schema(name: object) -> bool:
    return (
        isinstance(name, str)
        and STORE_SCHEMA.fullmatch(name) is not None
        and name not in RESERVED_SCHEMAS
        and not name.startswith(("pg_", "batten_guard"))
    )


def _agent_schema(value: object, stores: str) -> str:
    found = value.get("schema") if isinstance(value, dict) else None
    if value != {"schema": found} or not _own_schema(found) or found == stores:
        raise ValueError("unsupported stores binding agent")
    return cast("str", found)


def _audiences(value: object) -> dict[str, Audience]:
    found = value.get("audiences") if isinstance(value, dict) else None
    if not isinstance(found, dict) or set(cast("dict[str, Any]", value)) != {
        "audiences"
    }:
        raise ValueError("unsupported stores binding realtime")
    audiences: dict[str, Audience] = {}
    for channel, who in cast("dict[object, object]", found).items():
        if not isinstance(channel, str):
            raise ValueError("unsupported stores binding realtime")
        if who == "everyone":
            audiences[channel] = "everyone"
        elif isinstance(who, list) and all(
            isinstance(w, str) for w in cast("list[object]", who)
        ):
            audiences[channel] = frozenset(cast("list[str]", who))
        else:
            raise ValueError("unsupported stores binding realtime audience")
    return audiences


def check_declared(
    declared: set[str],
    plan: StoresPlan | None,
    *,
    embedded: bool = False,
    scheduled: bool = False,
) -> StoresPlan | None:
    if scheduled and (plan is None or "jobs" not in plan.components):
        raise ValueError("scheduled jobs need the stores binding to list jobs")
    if embedded and (plan is None or "audit" not in plan.components):
        raise ValueError("an embedded host needs the stores binding to list audit")
    if "channels" in declared and (plan is None or plan.notify is None):
        raise ValueError(
            "notification channels need the stores binding's notify setting"
        )
    return plan


def check_stores(settings: Mapping[str, object], plan: StoresPlan | None) -> None:
    listed = plan.components if plan is not None else ()
    if "messaging" in settings and "messaging" not in listed:
        raise ValueError("messaging requires the stores binding to list messaging")
    if "platform_assets" in settings and "platform" not in listed:
        raise ValueError("platform assets require the stores binding to list platform")


def check_transfers(
    given: object | None,
    storage: object | None,
    settings: Mapping[str, object],
    plan: StoresPlan | None,
) -> None:
    if given is None:
        return
    if plan is None or "transfers" not in plan.components:
        raise ValueError("transfers require the stores binding to list transfers")
    if "storage" not in settings or storage is None:
        raise ValueError("transfers require declared and bound storage")


def check_shared_stores(shared: bool, stores: StoresPlan | None) -> None:
    if shared and (
        stores is None or not {"audit", "identity"} <= set(stores.components)
    ):
        raise ValueError(
            "a shared table installation needs the stores binding to list audit and identity"
        )
