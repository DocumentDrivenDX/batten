"""Capability optionality, availability tracking, and named refusals (SD-047, SD-048)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from batten.contracts import (
    UNAVAILABLE_REASONS,
    CapabilityRefusal,
    CapabilityUnavailableError,
)

SETTINGS_KEYS = frozenset({
    "secrets",
    "connections",
    "ontology",
    "jobs",
    "schedules",
    "channels",
    "graph_data",
    "realtime",
    "governed_data",
    "model",
    "vector_search",
    "messaging",
    "platform_assets",
    "browser",
    "executables",
    "service_binding",
    "storage",
    "people",
    "batch_tables",
    "directory",
    "invitations",
    "agents",
})
_LIST_KEYS = {
    "connections": "id",
    "jobs": "id",
    "schedules": "id",
    "channels": "id",
    "storage": "resource",
    "messaging": "resource",
    "vector_search": "id",
    "agents": "id",
}
_NESTED = {
    "model": ("aliases", "id"),
    "governed_data": ("sources", "id"),
    "realtime": ("channels", "id"),
    "browser": ("sources", "id"),
    "executables": ("tools", "id"),
}
_ACCESSORS = {
    "services": "service_binding",
    "assets": "platform_assets",
    "messaging": "messaging",
    "browser": "browser",
    "vectors": "vector_search",
    "models": "model",
    "catalog": "governed_data",
    "realtime": "realtime",
    "graph": "graph_data",
    "notify": "channels",
    "jobs": "jobs",
    "ontology": "ontology",
    "secrets": "secrets",
    "egress": "connections",
    "batch_tables": "batch_tables",
    "directory": "directory",
    "invitations": "invitations",
    "executables": "executables",
    "people": "people",
}
_SINGLE_KEYS = (
    "connections",
    "ontology",
    "jobs",
    "schedules",
    "graph_data",
    "realtime",
    "governed_data",
    "vector_search",
    "messaging",
    "platform_assets",
    "browser",
    "executables",
    "service_binding",
    "people",
    "batch_tables",
    "directory",
    "invitations",
)
_DECLARED_LISTS = (
    ("connections", "connections", "id"),
    ("aliases", "model", "id"),
    ("channels", "channels", "id"),
    ("realtime", "realtime", "id"),
    ("jobs", "jobs", "id"),
    ("schedules", "schedules", "id"),
    ("sources", "governed_data", "id"),
    ("messages", "messaging", "resource"),
    ("collections", "vector_search", "id"),
    ("storage", "storage", "resource"),
    ("agents", "agents", "id"),
)


@dataclass(frozen=True)
class CapabilityRequirement:
    """One declared capability need and whether it is required (SD-047, SD-048)."""

    capability: str
    name: str
    required: bool = True

    def __post_init__(self) -> None:
        if type(self.capability) is not str or not self.capability:
            raise ValueError("capability requirement requires a capability id")
        if type(self.name) is not str or not self.name:
            raise ValueError("capability requirement requires a name")
        if type(self.required) is not bool:
            raise ValueError("capability requirement required flag must be a bool")


@dataclass(frozen=True)
class Optionality:
    sections: Mapping[str, bool]
    items: Mapping[tuple[str, str], bool]
    reasons: Mapping[str, str]

    def is_required(self, capability: str, name: str | None = None) -> bool:
        if name is not None and (capability, name) in self.items:
            return self.items[(capability, name)]
        return self.sections.get(capability, True)

    def reason_for(self, capability: str, name: str) -> str:
        specific = f"{capability}/{name}"
        if specific in self.reasons:
            return self.reasons[specific]
        return self.reasons.get(capability, "no_provider_configured")


def _collect_nested(
    declared: Any, opt: Optionality, pairs: list[tuple[str, str, bool]]
) -> None:
    if declared.graph is not None:
        g = declared.graph.graph
        pairs.append(("graph_data", g, opt.is_required("graph_data", g)))
    if declared.platform is not None:
        pairs.extend(
            ("platform_assets", r.id, r.required)
            for r in declared.platform.requirements
        )
    if declared.browser is not None:
        pairs.extend(
            ("browser", s.id, opt.is_required("browser", s.id))
            for s in declared.browser.sources
        )
    if declared.executables is not None:
        pairs.extend(
            ("executables", t.id, opt.is_required("executables", t.id))
            for t in declared.executables.tools
        )
    if declared.consumer:
        c = declared.consumer
        pairs.append(("service_binding", c, opt.is_required("service_binding", c)))


def collect_requirements(
    declared: Any, opt: Optionality
) -> tuple[CapabilityRequirement, ...]:
    pairs: list[tuple[str, str, bool]] = [
        (
            cap,
            str(getattr(item, id_field)),
            opt.is_required(cap, str(getattr(item, id_field))),
        )
        for attr, cap, id_field in _DECLARED_LISTS
        for item in getattr(declared, attr)
    ]
    pairs.extend(("secrets", s.purpose, s.required) for s in declared.secrets)
    _collect_nested(declared, opt, pairs)
    for attr, cap in (
        ("ontology", "ontology"),
        ("people", "people"),
        ("batch", "batch_tables"),
        ("directory", "directory"),
        ("invitations", "invitations"),
    ):
        if getattr(declared, attr):
            pairs.append((cap, cap, opt.is_required(cap)))
    return tuple(CapabilityRequirement(c, n, r) for c, n, r in pairs)


def _is_seq(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _bool_flag(entry: Mapping[str, object], key: str) -> bool:
    flag = entry["required"]
    if type(flag) is not bool:
        raise ValueError(f"{key} required flag must be a bool")
    return flag


def _strip_list(
    key: str,
    raw: Sequence[object],
    id_field: str,
    items: dict[tuple[str, str], bool],
) -> tuple[list[object], bool]:
    copied: list[object] = []
    flags: list[bool] = []
    for entry in raw:
        if isinstance(entry, Mapping) and "required" in entry:
            flag = _bool_flag(entry, key)
            item_id = entry.get(id_field)
            if isinstance(item_id, str) and item_id:
                items[(key, item_id)] = flag
            flags.append(flag)
            copied.append({k: v for k, v in entry.items() if k != "required"})
        else:
            if isinstance(entry, Mapping):
                flags.append(True)
            copied.append(entry)
    return copied, bool(flags) and not any(flags)


def _all_optional_flags(seq: Sequence[object]) -> bool:
    flags = [
        e.get("required")
        for e in seq
        if isinstance(e, Mapping) and type(e.get("required")) is bool
    ]
    return bool(seq) and len(flags) == len(seq) and not any(flags)


def _strip_mapping(
    key: str,
    value: Mapping[str, object],
    sections: dict[str, bool],
    items: dict[tuple[str, str], bool],
) -> dict[str, object]:
    copy = dict(value)
    if "required" in copy:
        sections[key] = _bool_flag(copy, key)
        copy.pop("required")
    if (
        key == "platform_assets"
        and key not in sections
        and _is_seq(copy.get("requirements"))
        and _all_optional_flags(cast(Sequence[object], copy["requirements"]))
    ):
        sections[key] = False
    nested = _NESTED.get(key)
    if nested is not None and nested[0] in copy and _is_seq(copy[nested[0]]):
        seq = cast(Sequence[object], copy[nested[0]])
        copy[nested[0]], all_opt = _strip_list(key, seq, nested[1], items)
        if all_opt and key not in sections:
            sections[key] = False
    return copy


def strip_optionality(
    settings: Mapping[str, object],
    unavailable: Mapping[str, str] | None = None,
) -> tuple[dict[str, object], Optionality]:
    reasons: dict[str, str] = {}
    for key, reason in (unavailable or {}).items():
        if type(reason) is not str or reason not in UNAVAILABLE_REASONS:
            raise ValueError(f"unknown unavailability reason for {key}")
        reasons[key] = reason
    sections: dict[str, bool] = {}
    items: dict[tuple[str, str], bool] = {}
    clean: dict[str, object] = {}
    for key, value in settings.items():
        if key == "secrets" and _is_seq(value):
            clean[key] = value
            if _all_optional_flags(cast(Sequence[object], value)):
                sections[key] = False
        elif key in _LIST_KEYS and _is_seq(value):
            seq = cast(Sequence[object], value)
            clean[key], all_opt = _strip_list(key, seq, _LIST_KEYS[key], items)
            if all_opt:
                sections[key] = False
        elif isinstance(value, Mapping):
            clean[key] = _strip_mapping(key, value, sections, items)
        else:
            clean[key] = value
    return clean, Optionality(sections, items, reasons)


class AvailabilityMixin:
    _availability: Availability

    def available(self, capability: str, name: str | None = None) -> bool:
        return self._availability.available(capability, name)

    def unavailable_reason(
        self, capability: str, name: str | None = None
    ) -> CapabilityRefusal | None:
        return self._availability.unavailable_reason(capability, name)

    def unavailable_capabilities(self) -> tuple[CapabilityRefusal, ...]:
        return self._availability.all_refusals()


class Availability:
    def __init__(self) -> None:
        self._declared: set[tuple[str, str]] = set()
        self._whole: dict[str, CapabilityRefusal] = {}
        self._items: dict[tuple[str, str], CapabilityRefusal] = {}

    def mark_declared(self, capability: str, name: str) -> None:
        self._declared.add((capability, name))

    def mark_unavailable(
        self, capability: str, name: str, reason: str, *, whole: bool = False
    ) -> None:
        refusal = CapabilityRefusal(capability, name, reason)
        if whole:
            self._whole[capability] = refusal
        else:
            self._items[(capability, name)] = refusal

    def available(self, capability: str, name: str | None = None) -> bool:
        if capability in self._whole:
            return False
        if name is not None:
            return (capability, name) in self._declared and (
                capability,
                name,
            ) not in self._items
        return any(
            cap == capability and (cap, n) not in self._items
            for cap, n in self._declared
        )

    def unavailable_reason(
        self, capability: str, name: str | None = None
    ) -> CapabilityRefusal | None:
        if name is not None and (capability, name) in self._items:
            return self._items[(capability, name)]
        return self._whole.get(capability)

    def all_refusals(self) -> tuple[CapabilityRefusal, ...]:
        seen = {
            (r.capability, r.name, r.reason): r
            for r in (*self._whole.values(), *self._items.values())
        }
        return tuple(seen[k] for k in sorted(seen))

    def check_accessor(self, accessor_key: str) -> None:
        if accessor_key.startswith("storage:"):
            res = accessor_key.removeprefix("storage:assigned:").removeprefix(
                "storage:"
            )
            refusal = self.unavailable_reason("storage", res)
        else:
            cap = _ACCESSORS.get(accessor_key)
            refusal = None if cap is None else self._whole.get(cap)
            if refusal is None and accessor_key == "jobs":
                refusal = self._whole.get("schedules")
        if refusal is not None:
            raise CapabilityUnavailableError(
                refusal.capability, refusal.name, refusal.reason
            )


def _item_id(cap: str, entry: object) -> str | None:
    if not isinstance(entry, Mapping):
        return None
    field = (
        "purpose"
        if cap == "secrets"
        else _LIST_KEYS.get(cap, _NESTED[cap][1] if cap in _NESTED else "id")
    )
    val = entry.get(field)
    return val if isinstance(val, str) and val else None


def _channel_ok(entry: Mapping[str, object], bound: Mapping[str, Any]) -> bool:
    cid, templates = entry.get("id"), entry.get("templates")
    found = bound.get(cid) if isinstance(cid, str) else None
    return (
        found is not None
        and _is_seq(templates)
        and set(cast(Sequence[object], templates)) <= set(found.templates)
    )


def _mark_single(key: str, val: object, avail: Availability) -> None:
    if key in _LIST_KEYS and _is_seq(val):
        for entry in cast(Sequence[object], val):
            name = _item_id(key, entry)
            if name is not None:
                avail.mark_declared(key, name)
    elif key == "graph_data" and isinstance(val, Mapping):
        avail.mark_declared(key, str(val.get("graph", key)))
    elif key == "service_binding" and isinstance(val, Mapping):
        avail.mark_declared(key, str(val.get("consumer", key)))
    else:
        avail.mark_declared(key, key)


def prepare_optional_settings(
    settings: Mapping[str, object],
    unavailable: Mapping[str, str] | None,
    bindings: Mapping[str, object | None],
) -> tuple[dict[str, object], Availability, dict[str, dict[str, str]]]:
    clean, opt = strip_optionality(settings, unavailable)
    avail = Availability()
    partial: dict[str, dict[str, str]] = {"model": {}, "channels": {}, "secrets": {}}
    for key in _SINGLE_KEYS:
        if key not in clean:
            continue
        _mark_single(key, clean[key], avail)
        if bindings.get(key) is None and not opt.is_required(key):
            avail.mark_unavailable(key, key, opt.reason_for(key, key), whole=True)
            clean.pop(key, None)
    for cap, inner in (
        ("storage", "storage"),
        ("model", "aliases"),
        ("channels", "channels"),
        ("secrets", "secrets"),
    ):
        _filter_items(clean, opt, avail, cap, inner, bindings.get(cap), partial)
    if "agents" in clean and "model" not in clean and not opt.is_required("agents"):
        avail.mark_unavailable(
            "agents", "agents", opt.reason_for("agents", "agents"), whole=True
        )
        clean.pop("agents", None)
    return clean, avail, partial


def _extract_items(cap: str, raw: object, inner: str) -> list[object] | None:
    if cap == "model":
        if not isinstance(raw, Mapping) or not _is_seq(raw.get(inner)):
            return None
        return list(cast(Sequence[object], raw[inner]))
    return list(cast(Sequence[object], raw)) if _is_seq(raw) else None


def _item_bound(cap: str, entry: object, bound: Mapping[str, Any]) -> bool:
    if cap == "channels":
        return isinstance(entry, Mapping) and _channel_ok(entry, bound)
    return _item_id(cap, entry) in bound


def _filter_items(
    clean: dict[str, object],
    opt: Optionality,
    avail: Availability,
    cap: str,
    inner: str,
    binding: object | None,
    partial: dict[str, dict[str, str]],
) -> None:
    if cap not in clean:
        return
    raw = clean[cap]
    items = _extract_items(cap, raw, inner)
    if items is None:
        return
    attr = {
        "model": "aliases",
        "channels": "channels",
        "secrets": "bindings",
        "storage": "resources",
    }[cap]
    bound = cast(Mapping[str, Any], getattr(binding, attr, {})) if binding else {}
    kept: list[object] = []
    for entry in items:
        name = _item_id(cap, entry)
        if name is not None:
            avail.mark_declared(cap, name)
        req = (
            entry["required"]
            if cap == "secrets"
            and isinstance(entry, Mapping)
            and type(entry.get("required")) is bool
            else (opt.is_required(cap, name) if name else opt.is_required(cap))
        )
        if not _item_bound(cap, entry, bound) and not req and name is not None:
            reason = opt.reason_for(cap, name)
            avail.mark_unavailable(cap, name, reason)
            if cap in partial:
                partial[cap][name] = reason
        else:
            kept.append(entry)
    if not kept and items:
        avail.mark_unavailable(cap, cap, opt.reason_for(cap, cap), whole=True)
        clean.pop(cap, None)
    else:
        clean[cap] = (
            {**cast(Mapping[str, object], raw), inner: kept} if cap == "model" else kept
        )
