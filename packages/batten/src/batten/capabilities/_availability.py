from __future__ import annotations

from batten.contracts import CapabilityRefusal, CapabilityUnavailableError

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
        caps_with_items = {cap for cap, _ in self._items}
        refusals = [*self._items.values()]
        refusals.extend(
            r for cap, r in self._whole.items() if cap not in caps_with_items
        )
        return tuple(sorted(refusals, key=lambda r: (r.capability, r.name, r.reason)))

    def multiple_refusals(self, accessor_key: str) -> CapabilityRefusal | None:
        cap = _ACCESSORS.get(accessor_key)
        if cap is None or cap not in self._whole:
            return None
        if sum(c == cap for c, _ in self._items) > 1:
            return self._whole[cap]
        return None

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
