"""Permissions in the host: derive egress approvals from grants, refuse unmet required
permissions at admission, and check the ledger at every call."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace

from batten.jobs import ScheduleSpec
from batten.network.egress import Permit, PublicPermit
from batten.permissions import GrantSet, Item, Ledger, LiveGrants, PermissionsError

from ._authority import PermissionGate, ScopeGate
from ._bindings import EgressBinding
from ._declared import Declared, guard_names

GUARDED = {
    "vector": "vector/resource",
    "messaging": "messaging/resource",
    "realtime": "realtime/channel",
    "notify": "notify/channel",
    "model": "model/alias",
    "governed": "governed/table",
    "platform": "platform/requirement",
    "browser": "browser/source",
    "executables": "executables/tool",
    "storage": "storage/resource",
    "people": "people/read",
    "tables": "tables/batch",
    "directory": "directory/read",
    "invitations": "invitations/admit",
}
SINGLE = frozenset({"graph", "ontology", "services"})
_UNGRANTED = (
    ["governed", "choose", "warehouse"],
    ["governed", "warehouses"],
    ["governed", "grants"],
)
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

    def __init__(
        self,
        live: LiveGrants,
        keys: frozenset[str],
        functions: Mapping[str, str] | None = None,
        names: Mapping[str, str] | None = None,
        schedules: Mapping[str, str] | None = None,
    ) -> None:
        self._live, self._keys = live, keys
        self._functions = dict(functions or {})
        self._schedules = dict(schedules or {})
        self._names = dict(names or {})

    def _run_as(self, head: str, parts: list[str]) -> str | None:
        table = self._functions if head == "jobs" else self._schedules
        function = table.get(parts[2]) if len(parts) > 2 else None
        return None if function is None else f"jobs/run-as/{function}"

    def _key(self, operation: str) -> str | None:
        parts = operation.split(":")
        head = parts[0]
        if head in ("jobs", "schedules"):
            return self._run_as(head, parts)
        if head in SINGLE or head == "agent":
            return self._single(parts)
        if parts[:2] == ["messaging", "stage"] and len(parts) == 3:
            return f"messaging/stage/{parts[2]}"  # staging in an action, apart from publish
        # A choice, the picker read and the grants report grant nothing. A source named
        # `warehouse` stays `governed/table/warehouse` and is not this operation.
        if parts in _UNGRANTED:
            return ""
        return _guarded_key(parts)

    def _single(self, parts: list[str]) -> str | None:
        """Capabilities with one declared name: a graph's writes are asked for apart from
        its reads, a consumer covers every requirement it uses, and ontology access is per
        module for reads and per action for invocations."""
        head = parts[0]
        if head == "agent":
            return _agent_key(parts)
        if head == "ontology":
            if len(parts) == 3 and parts[1] in ("read", "invoke"):
                return f"ontology/{parts[1]}/{parts[2]}"
            return None
        name = self._names.get(head)
        if name is None:
            return None
        if head == "services":
            return f"services/consumer/{name}"
        return f"graph/{'write' if parts[1:] == ['apply'] else 'resource'}/{name}"

    async def stage_status(self, resource: str) -> str:
        """`approved`, `denied`, `revoked`, `expired`, `absent` or `unavailable`."""
        key = f"messaging/stage/{resource}"
        return await self._live.status(key) if key in self._keys else "absent"

    async def allowed(self, operation: str) -> bool:
        if operation.startswith("secret:"):
            return await self._secret(operation.removeprefix("secret:"))
        key = self._key(operation)
        if key == "":
            return True
        if key is None:
            return False
        if key not in self._keys:
            return False
        return await self._live.allowed(key)

    async def params(self, operation: str) -> Mapping[str, object] | None:
        """What was approved for the operation's permission; None unless approved."""
        key = self._key(operation)
        return await self._live.params(key) if key and key in self._keys else None

    async def _secret(self, purpose: str) -> bool:
        key = f"secrets/use/{purpose}"
        return key not in self._keys or await self._live.allowed(key)

    async def egress(
        self, host: str, purpose: str | None, audience: str | None
    ) -> bool:
        needed = [f"egress/host/{host}"]
        if purpose is not None:
            needed.append(f"secrets/send/{purpose}@{host}")
        if audience is not None:
            needed.append(f"egress/person/{audience}@{host}")
        for key in needed:
            if not await self._live.allowed(key):
                return False
        return True

    async def public(self, connection: str) -> bool:
        return await self._live.allowed(f"egress/public/{connection}")


def _guarded_key(parts: list[str]) -> str | None:
    if len(parts) <= 2:
        return None
    if parts[:2] == ["governed", "statement"]:
        return f"governed/statement/{parts[2]}"  # the text is approved apart from its tables
    prefix = GUARDED.get(parts[0])
    return None if prefix is None else f"{prefix}/{parts[2]}"


def _agent_key(parts: list[str]) -> str | None:
    """`agent:session:<agent>` and `agent:tool:<agent>:<operation>` (CONTRACT-033)."""
    if len(parts) == 3 and parts[1] == "session":
        return f"agent/session/{parts[2]}"
    if len(parts) == 4 and parts[1] == "tool":
        return f"agent/tool/{parts[2]}/{parts[3]}"
    return None


def _public(approved: Mapping[str, Item], declared: Declared) -> dict[str, int]:
    """Each approved public-fetch connection and its rate: the approved `per_minute`, which
    an approver may lower, or what was asked for."""
    found: dict[str, int] = {}
    for spec in declared.connections:
        item = approved.get(f"egress/public/{spec.id}")
        if spec.host is not None or item is None:
            continue
        rate = item.params.get("per_minute", spec.public_per_minute)
        if isinstance(rate, int) and not isinstance(rate, bool) and rate > 0:
            found[spec.id] = rate
    return found


def _paired(keys: Iterable[str], prefix: str) -> dict[str, frozenset[str]]:
    """`<prefix><name>@<host>` keys as the hosts each name may go to."""
    found: dict[str, set[str]] = {}
    for key in keys:
        if key.startswith(prefix):
            name, _, host = key.removeprefix(prefix).partition("@")
            found.setdefault(name, set()).add(host)
    return {name: frozenset(hosts) for name, hosts in found.items()}


class PermissionRuntime:
    """Passes everything through when no ledger is bound, so existing hosts are unchanged."""

    def __init__(
        self,
        binding: PermissionBindingConfig | None,
        keys: frozenset[str],
        declared: Declared,
    ) -> None:
        self._binding, self._keys = binding, keys
        self._guard: PermissionGuard | None = None
        if binding is not None:
            live = LiveGrants(binding.ledger, binding.application, binding.revision)
            self._guard = PermissionGuard(
                live,
                keys,
                {x.id: x.function for x in declared.jobs},
                guard_names(declared),
                {x.id: x.function for x in declared.schedules},
            )

    def gate(self, gate: ScopeGate) -> ScopeGate:
        if self._guard is None:
            return gate
        return PermissionGate(gate, self._guard)

    @property
    def egress_permit(self) -> Permit | None:
        """Asked before every request; None when no ledger is bound."""
        return None if self._guard is None else self._guard.egress

    @property
    def public_permit(self) -> PublicPermit | None:
        """Asked before every public fetch; None when no ledger is bound."""
        return None if self._guard is None else self._guard.public

    @property
    def operation_guard(self) -> Callable[[str], Awaitable[bool]] | None:
        """Asks the ledger whether an operation name may run; None when no ledger is bound."""
        return None if self._guard is None else self._guard.allowed

    @property
    def stage_status(self) -> Callable[[str], Awaitable[str]] | None:
        """The use-time status of `messaging/stage/<resource>` for an action that emits
        messages; None when no ledger is bound."""
        guard = self._guard
        return None if guard is None else guard.stage_status

    async def job_access(self, schedule: ScheduleSpec) -> bool:
        """The supervisor's per-firing check: stop a schedule whose grant was revoked."""
        guard = self._guard
        return guard is None or await guard.allowed(f"schedules:fire:{schedule.id}")

    def egress(
        self, binding: EgressBinding | None, declared: Declared
    ) -> EgressBinding | None:
        """Hosts, the hosts each secret and each person's token may go to, and the
        public-fetch connection with its rate, come from approved grants, never from the
        binding."""
        grants = self._binding.grants if self._binding else None
        if grants is None or binding is None:
            return binding
        approved = {i.key: i for i in grants.items if i.status == "approved"}
        hosts = frozenset(
            k.split("/", 2)[2] for k in approved if k.startswith("egress/host/")
        )
        for spec in declared.connections:
            if spec.host is None:
                continue
            item = approved.get(f"egress/host/{spec.host}")
            allowed = item.params.get("methods") if item else None
            if isinstance(allowed, list) and not spec.methods <= set(map(str, allowed)):
                raise PermissionsError("permission_denied", f"methods of {spec.host}")
        caps = replace(
            binding.caps,
            approved_hosts=hosts,
            secret_hosts=_paired(approved, "secrets/send/"),
            person_hosts=_paired(approved, "egress/person/"),
            public_fetch=_public(approved, declared),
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
