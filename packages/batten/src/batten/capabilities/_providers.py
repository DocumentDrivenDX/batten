"""Provider descriptors and explicit provider registry (SD-047, SD-048)."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from batten.contracts import CapabilityUnavailableError

RIGHTS_MODES = frozenset({"application", "person", "both", "none"})
PROVIDER_SCOPES = frozenset({"hosted", "local_only", "test_only"})
_ID_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{0,127}$")


class ProviderRegistryError(Exception):
    """Refusal raised by provider registration or resolution."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


def _check_names(value: object, field: str) -> None:
    if not isinstance(value, frozenset) or any(
        type(x) is not str or not x for x in value
    ):
        raise ProviderRegistryError("invalid_provider", field)


def _check_query(interface: object, major: int | None) -> None:
    if type(interface) is not str or not interface:
        raise ProviderRegistryError("invalid_provider", "interface")
    if major is not None and (type(major) is not int or major < 1):
        raise ProviderRegistryError("invalid_provider", "major")


@dataclass(frozen=True)
class ProviderDescriptor:
    """Self-description of one capability provider (SD-048 rule 1)."""

    id: str
    interface: str
    majors: tuple[int, ...]
    rights: str
    features: frozenset[str] = frozenset()
    settings: frozenset[str] = frozenset()
    secrets: frozenset[str] = frozenset()
    addresses: tuple[str, ...] = ()
    scope: str = "hosted"
    requires_databricks: bool = False
    requires_person_in_databricks: bool = False

    def __post_init__(self) -> None:
        for field, val in (("id", self.id), ("interface", self.interface)):
            if type(val) is not str or _ID_PATTERN.fullmatch(val) is None:
                raise ProviderRegistryError("invalid_provider", field)
        if (
            type(self.majors) is not tuple
            or not self.majors
            or any(type(m) is not int or m < 1 for m in self.majors)
            or len(set(self.majors)) != len(self.majors)
        ):
            raise ProviderRegistryError("invalid_provider", "majors")
        if type(self.rights) is not str or self.rights not in RIGHTS_MODES:
            raise ProviderRegistryError("invalid_provider", "rights")
        for field, val in (
            ("features", self.features),
            ("settings", self.settings),
            ("secrets", self.secrets),
        ):
            _check_names(val, field)
        if type(self.addresses) is not tuple or any(
            type(a) is not str or not a for a in self.addresses
        ):
            raise ProviderRegistryError("invalid_provider", "addresses")
        if type(self.scope) is not str or self.scope not in PROVIDER_SCOPES:
            raise ProviderRegistryError("invalid_provider", "scope")
        for field, val in (
            ("requires_databricks", self.requires_databricks),
            ("requires_person_in_databricks", self.requires_person_in_databricks),
        ):
            if type(val) is not bool:
                raise ProviderRegistryError("invalid_provider", field)

    def supports_major(self, major: int) -> bool:
        return type(major) is int and major in self.majors

    def supports_feature(self, feature: str) -> bool:
        return type(feature) is str and feature in self.features

    def is_local_or_test(self) -> bool:
        return self.scope in ("local_only", "test_only")


@dataclass(frozen=True)
class ProviderEntry:
    """Registered provider descriptor paired with an optional inert factory."""

    descriptor: ProviderDescriptor
    factory: Callable[..., object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.descriptor, ProviderDescriptor):
            raise ProviderRegistryError("invalid_provider", "descriptor")
        if self.factory is not None and not callable(self.factory):
            raise ProviderRegistryError("invalid_provider", "factory")


class ProviderRegistry:
    """Explicit registry of capability providers with no discovery or fallback."""

    def __init__(
        self, entries: Sequence[ProviderDescriptor | ProviderEntry] = ()
    ) -> None:
        self._entries: dict[str, ProviderEntry] = {}
        for item in entries:
            self.register(item)

    def register(
        self,
        provider: ProviderDescriptor | ProviderEntry,
        factory: Callable[..., object] | None = None,
    ) -> None:
        if isinstance(provider, ProviderEntry):
            if factory is not None:
                raise ProviderRegistryError("invalid_provider", "factory")
            entry = provider
        elif isinstance(provider, ProviderDescriptor):
            entry = ProviderEntry(provider, factory)
        else:
            raise ProviderRegistryError("invalid_provider", "descriptor")
        if entry.descriptor.id in self._entries:
            raise ProviderRegistryError("duplicate_provider", entry.descriptor.id)
        self._entries[entry.descriptor.id] = entry

    def get(self, provider_id: str) -> ProviderDescriptor | None:
        found = self._entries.get(provider_id)
        return None if found is None else found.descriptor

    def require(self, provider_id: str) -> ProviderDescriptor:
        return self.entry(provider_id).descriptor

    def entry(self, provider_id: str) -> ProviderEntry:
        found = self._entries.get(provider_id)
        if found is None:
            raise ProviderRegistryError("unknown_provider", provider_id)
        return found

    def descriptors(self) -> tuple[ProviderDescriptor, ...]:
        return tuple(self._entries[k].descriptor for k in sorted(self._entries))

    def has_feature(self, provider_id: str, feature: str) -> bool:
        return self.require(provider_id).supports_feature(feature)

    def for_interface(
        self,
        interface: str,
        major: int | None = None,
        *,
        features: frozenset[str] = frozenset(),
        hosted: bool = False,
    ) -> tuple[ProviderDescriptor, ...]:
        _check_query(interface, major)
        matched = [
            e.descriptor
            for e in self._entries.values()
            if e.descriptor.interface == interface
            and (major is None or e.descriptor.supports_major(major))
            and features <= e.descriptor.features
            and not (hosted and e.descriptor.is_local_or_test())
        ]
        return tuple(sorted(matched, key=lambda d: d.id))

    def resolve(
        self,
        interface: str,
        major: int,
        *,
        provider_id: str | None = None,
        required_features: frozenset[str] = frozenset(),
        hosted: bool = True,
        allow_databricks: bool = False,
        allow_person_in_databricks: bool = False,
        requirement_name: str | None = None,
    ) -> ProviderEntry:
        _check_query(interface, major)
        name = requirement_name or (
            provider_id if provider_id is not None else interface
        )
        if provider_id is not None:
            return self._resolve_explicit(
                interface,
                major,
                provider_id,
                required_features,
                hosted,
                allow_databricks,
                allow_person_in_databricks,
                name,
            )
        if hosted:
            raise CapabilityUnavailableError(interface, name, "no_provider_configured")
        return self._resolve_implicit(
            interface,
            major,
            required_features,
            allow_databricks,
            allow_person_in_databricks,
            name,
        )

    def _resolve_explicit(
        self,
        interface: str,
        major: int,
        provider_id: str,
        required_features: frozenset[str],
        hosted: bool,
        allow_databricks: bool,
        allow_person_in_databricks: bool,
        name: str,
    ) -> ProviderEntry:
        entry = self.entry(provider_id)
        desc = entry.descriptor
        if (
            desc.interface != interface
            or not desc.supports_major(major)
            or not required_features <= desc.features
        ):
            raise ProviderRegistryError("capability_incompatible", provider_id)
        if hosted and desc.is_local_or_test():
            raise ProviderRegistryError("provider_refused", provider_id)
        if desc.requires_person_in_databricks and not allow_person_in_databricks:
            raise CapabilityUnavailableError(
                interface, name, "needs_person_in_databricks"
            )
        if desc.requires_databricks and not allow_databricks:
            raise CapabilityUnavailableError(interface, name, "needs_databricks")
        return entry

    def _resolve_implicit(
        self,
        interface: str,
        major: int,
        required_features: frozenset[str],
        allow_databricks: bool,
        allow_person_in_databricks: bool,
        name: str,
    ) -> ProviderEntry:
        eligible: list[ProviderEntry] = []
        blocked: list[ProviderDescriptor] = []
        for entry in self._entries.values():
            desc = entry.descriptor
            if (
                desc.interface != interface
                or not desc.supports_major(major)
                or not required_features <= desc.features
            ):
                continue
            if (
                desc.requires_person_in_databricks and not allow_person_in_databricks
            ) or (desc.requires_databricks and not allow_databricks):
                blocked.append(desc)
            else:
                eligible.append(entry)
        if len(eligible) == 1:
            return eligible[0]
        if len(eligible) > 1:
            raise ProviderRegistryError("provider_ambiguous", interface)
        if blocked:
            all_person = all(
                d.requires_person_in_databricks and not allow_person_in_databricks
                for d in blocked
            )
            reason = "needs_person_in_databricks" if all_person else "needs_databricks"
            raise CapabilityUnavailableError(interface, name, reason)
        raise CapabilityUnavailableError(interface, name, "no_provider_configured")

    def __contains__(self, provider_id: object) -> bool:
        return isinstance(provider_id, str) and provider_id in self._entries

    def __len__(self) -> int:
        return len(self._entries)
