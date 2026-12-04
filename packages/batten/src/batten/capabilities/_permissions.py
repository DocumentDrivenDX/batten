"""Permissions in the host: derive egress approvals from grants, refuse unmet required
permissions at admission, and check the ledger at every call."""

from __future__ import annotations

from dataclasses import dataclass, replace

from batten.permissions import GrantSet, Ledger, LiveGrants, PermissionsError

from ._authority import PermissionGate, ScopeGate
from ._bindings import EgressBinding
from ._declared import Declared

GUARDED = {
    "vector": "vector/resource",
    "messaging": "messaging/resource",
    "realtime": "realtime/channel",
    "notify": "notify/channel",
    "model": "model/alias",
    "governed": "governed/table",
    "platform": "platform/requirement",
}
_CODES = {
    "denied": "permission_denied",
    "revoked": "permission_revoked",
    "expired": "permission_expired",
}


@dataclass(frozen=True)
class PermissionBindingConfig:
    """Operator configuration: the ledger, the application revision it governs, and the
    grants read from it just before the host starts."""

    ledger: Ledger
    application: str
    revision: str
    grants: GrantSet


class PermissionGuard:
    """Maps a capability's operation name to its permission key and asks the ledger."""

    def __init__(self, live: LiveGrants, keys: frozenset[str]) -> None:
        self._live, self._keys = live, keys

    def _key(self, operation: str) -> str | None:
        parts = operation.split(":")
        prefix = GUARDED.get(parts[0])
        if prefix is None:
            return ""
        if len(parts) > 2:
            return f"{prefix}/{parts[2]}"
        return None

    async def allowed(self, operation: str) -> bool:
        key = self._key(operation)
        if key == "":
            return True
        if key is None:
            return False
        if key not in self._keys:
            return False
        return await self._live.allowed(key)


class PermissionRuntime:
    """Passes everything through when no ledger is bound, so existing hosts are unchanged."""

    def __init__(
        self, binding: PermissionBindingConfig | None, keys: frozenset[str]
    ) -> None:
        self._binding, self._keys = binding, keys

    def gate(self, gate: ScopeGate) -> ScopeGate:
        binding = self._binding
        if binding is None:
            return gate
        live = LiveGrants(binding.ledger, binding.application, binding.revision)
        return PermissionGate(gate, PermissionGuard(live, self._keys))

    def egress(
        self, binding: EgressBinding | None, declared: Declared
    ) -> EgressBinding | None:
        """Hosts and secret-to-host pairs come from approved grants, never from the binding."""
        grants = self._binding.grants if self._binding else None
        if grants is None or binding is None:
            return binding
        approved = {i.key: i for i in grants.items if i.status == "approved"}
        hosts = frozenset(
            k.split("/", 2)[2] for k in approved if k.startswith("egress/host/")
        )
        paired: dict[str, set[str]] = {}
        for key in approved:
            if key.startswith("secrets/send/"):
                purpose, _, host = key.split("/", 2)[2].partition("@")
                paired.setdefault(purpose, set()).add(host)
        for spec in declared.connections:
            item = approved.get(f"egress/host/{spec.host}")
            allowed = item.params.get("methods") if item else None
            if isinstance(allowed, list) and not spec.methods <= set(map(str, allowed)):
                raise PermissionsError("permission_denied", f"methods of {spec.host}")
        caps = replace(
            binding.caps,
            approved_hosts=hosts,
            secret_hosts={p: frozenset(h) for p, h in paired.items()},
        )
        return replace(binding, caps=caps)

    def require(self, declared_keys: dict[str, bool]) -> None:
        """Refuse the application while a required permission is not approved."""
        if self._binding is None:
            return
        status = {i.key: i.status for i in self._binding.grants.items}
        for key, required in sorted(declared_keys.items()):
            found = status.get(key, "pending")
            if required and found != "approved":
                code = _CODES.get(found, "permission_pending")
                raise PermissionsError(code, key)
