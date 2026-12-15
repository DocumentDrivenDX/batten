"""What readers of the ledger see: items, pending requests and the use-time check."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from ._values import PermissionsError, Request


@dataclass(frozen=True)
class Item:
    """One declared permission and where it stands."""

    key: str
    required: bool
    status: str
    request: str
    valid_until: str | None = None
    params: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Pending:
    """A request awaiting a decision, with what the previous revision was granted."""

    request: Request
    version: int
    previous: Mapping[str, object] | None


@dataclass(frozen=True)
class Listed:
    """A request as an operator sees it: status now, the version a decision must name, and
    the grant it produced."""

    request: Request
    status: str
    version: int
    grant: str | None = None
    valid_until: str | None = None


@dataclass(frozen=True)
class GrantSet:
    """The permissions of one application revision at one ledger version."""

    version: int
    items: tuple[Item, ...]

    def status(self, key: str) -> str:
        found = [i for i in self.items if i.key == key]
        return found[0].status if found else "absent"

    def unmet(self) -> tuple[Item, ...]:
        """Required permissions that are not approved."""
        return tuple(i for i in self.items if i.required and i.status != "approved")


class StatusSource(Protocol):
    async def key_status(self, application: str, revision: str, key: str) -> str: ...
    async def grants(self, application: str, revision: str) -> GrantSet: ...


class LiveGrants:
    """The use-time check: reads the ledger at its current version on every call, and fails
    closed when the ledger cannot be read."""

    def __init__(self, ledger: StatusSource, application: str, revision: str) -> None:
        self._ledger, self._application, self._revision = ledger, application, revision

    async def status(self, key: str) -> str:
        try:
            return await self._ledger.key_status(self._application, self._revision, key)
        except PermissionsError:
            return "unavailable"

    async def allowed(self, key: str) -> bool:
        return await self.status(key) == "approved"

    async def params(self, key: str) -> Mapping[str, object] | None:
        """What was approved, which a decision may have narrowed; None unless approved."""
        try:
            found = await self._ledger.grants(self._application, self._revision)
        except PermissionsError:
            return None
        for item in found.items:
            if item.key == key and item.status == "approved":
                return item.params
        return None
