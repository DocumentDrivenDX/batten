"""What an application declares about its resources, and one decision (CONTRACT-035)."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, cast

from batten.contracts import Actor, Operation

ANY = "*"
MAX_DEPTH = 4
ALLOWED, EXCLUDED = "allowed", "excluded"
NOT_ENTITLED, UNAVAILABLE = "not_entitled", "entitlement_unavailable"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")


@dataclass(frozen=True)
class Kind:
    id: str
    parent: str | None = None
    resolve: str | None = None


@dataclass(frozen=True)
class EntitlementSettings:
    """The parsed `batten.entitlements` settings."""

    kinds: Mapping[str, Kind]
    actions: frozenset[str]
    grants: str = "entitlements"
    held_action: str = "read"

    @property
    def resolves(self) -> frozenset[str]:
        """The operations that read a record's id and parent. Each must be a query."""
        return frozenset(k.resolve for k in self.kinds.values() if k.resolve)


@dataclass(frozen=True)
class EntitlementRow:
    """One row of the application's entitlement record."""

    subject_kind: str
    subject: str
    action: str
    resource_kind: str
    resource_id: str
    effect: str
    expires_at: datetime | None = None


@dataclass(frozen=True)
class Decision:
    """`chain` is each resource the decision looked at, as `(kind, id)`: the record first,
    then its parents, as the records say. It is empty when the record was not resolved."""

    allowed: bool
    reason: str
    chain: tuple[tuple[str, str], ...] = ()


class EntitlementRows(Protocol):
    async def __call__(
        self, subjects: Collection[str], ids: Collection[str]
    ) -> Sequence[EntitlementRow]:
        """The rows whose subject is one of `subjects` and whose resource id is one of
        `ids`, read as the application's batch actor. It may return more."""
        ...


# The groups the identity provider reports for a person, or None when it cannot tell.
Groups = Callable[[Actor], Collection[str] | None]


def _signed_in(actor: Actor) -> str:
    return actor.subject


@dataclass(frozen=True)
class EntitlementSource:
    """What a host gives `HostServices.entitlements`. `person` is the subject a person's rows
    name: their sign-in subject, or the permanent id of somebody only an invitation admitted
    (SD-034 5.4). It raises when the host cannot tell."""

    settings: EntitlementSettings
    rows: EntitlementRows = field(repr=False)
    groups: Groups = field(repr=False)
    person: Callable[[Actor], str] = field(default=_signed_in, repr=False)


def _invalid(message: str) -> ValueError:
    return ValueError(f"invalid_declaration: {message}")


def _name(value: object, what: str) -> str:
    if not isinstance(value, str) or _NAME.fullmatch(value) is None:
        raise _invalid(f"{what} is not a valid name")
    return value


def _kind(value: object) -> Kind:
    if (
        not isinstance(value, Mapping)
        or "id" not in value
        or not set(value) <= {"id", "parent", "resolve"}
    ):
        raise _invalid("a kind takes id, parent and resolve")
    item = cast(Mapping[str, object], value)
    parent, resolve = item.get("parent"), item.get("resolve")
    if resolve is not None and (not isinstance(resolve, str) or not resolve):
        raise _invalid("resolve is not an operation name")
    if parent is not None and resolve is None:
        raise _invalid("a kind with a parent needs resolve")
    return Kind(
        _name(item["id"], "kind id"),
        None if parent is None else _name(parent, "parent kind"),
        resolve,
    )


def _list(value: object, what: str) -> list[object]:
    if not isinstance(value, list | tuple) or not value:
        raise _invalid(f"{what} is not a list with members")
    return list(cast(Sequence[object], value))


def _check_depth(kinds: Mapping[str, Kind]) -> None:
    for kind in kinds.values():
        current, depth = kind, 1
        while current.parent is not None:
            if current.parent not in kinds:
                raise _invalid(f"parent kind {current.parent} is not declared")
            current, depth = kinds[current.parent], depth + 1
            if depth > MAX_DEPTH:
                raise _invalid(f"kind {kind.id} has more than {MAX_DEPTH} levels")


def parse_entitlements(settings: object) -> EntitlementSettings:
    """The settings, or `ValueError` (`invalid_declaration`) naming the first fault."""
    fields = {"kinds", "actions", "grants", "held_action"}
    if not isinstance(settings, Mapping) or not set(settings) <= fields:
        raise _invalid("entitlements take kinds, actions, grants and held_action")
    given = cast(Mapping[str, object], settings)
    listed = [_kind(item) for item in _list(given.get("kinds"), "kinds")]
    kinds = {kind.id: kind for kind in listed}
    if len(kinds) != len(listed):
        raise _invalid("two kinds share an id")
    _check_depth(kinds)
    names = [_name(a, "action") for a in _list(given.get("actions"), "actions")]
    if "held_action" in given and given["held_action"] not in names:
        raise _invalid("held_action is not one of the actions")
    return EntitlementSettings(
        kinds,
        frozenset(names),
        _name(given.get("grants", "entitlements"), "grants"),
        _name(given.get("held_action", "read"), "held_action"),
    )


def check_operations(
    settings: EntitlementSettings, operations: Mapping[str, Operation]
) -> None:
    """Refuse a declaration the operations do not match, so that no declared check can be
    missing when a call arrives."""
    for name in settings.resolves:
        found = operations.get(name)
        if found is None or found.mutation or found.resource is not None:
            raise _invalid(f"resolve {name} is not a query without a resource")
    for operation in operations.values():
        resource = operation.resource
        if resource is None:
            continue
        kind = settings.kinds.get(resource.kind)
        if kind is None or resource.action not in settings.actions:
            raise _invalid(f"{operation.id} names an undeclared kind or action")
        if kind.resolve is None:
            raise _invalid(f"{operation.id} needs kind {kind.id} to declare resolve")
