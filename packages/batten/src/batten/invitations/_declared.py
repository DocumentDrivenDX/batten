"""What a release declares about invitations, and what the operator allows (SD-034, 5.3)."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import cast

from batten.contracts import Operation

from ._values import RoleRule, Rules

INVITE = "invite"
MAX_LIFETIME_DAYS = 365
MAX_USES = 10_000
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


@dataclass(frozen=True)
class Declaration:
    """The release's `invitations` setting: the roles an invitation may give, and the
    operation the host runs, as the batch actor, after somebody joins."""

    roles: Mapping[str, RoleRule]
    joined: str


@dataclass(frozen=True)
class Allowance:
    """The operator's `access.invitations` ceilings for one deployment."""

    max_lifetime: timedelta
    max_uses: int


def _invalid(message: str) -> ValueError:
    return ValueError(f"invalid_declaration: {message}")


def _names(value: object, what: str) -> frozenset[str]:
    if (
        not isinstance(value, list | tuple)
        or not value
        or not all(isinstance(v, str) and _NAME.fullmatch(v) for v in value)
    ):
        raise _invalid(f"{what} is not a list of names")
    names = cast(Sequence[str], value)
    if len(set(names)) != len(names):
        raise _invalid(f"{what} names one twice")
    return frozenset(names)


def _role(raw: object, fields: object) -> RoleRule:
    keys = {"inviters", "scopes", "sharedLink"}
    if not isinstance(raw, Mapping) or not {"inviters", "scopes"} <= set(raw) <= keys:
        raise _invalid("an invitable role takes inviters, scopes and sharedLink")
    item = cast(Mapping[str, object], raw)
    shared = item.get("sharedLink", False)
    if not isinstance(shared, bool):
        raise _invalid("sharedLink is true or false")
    given = () if fields is None else tuple(sorted(_names(fields, "joinFields")))
    return RoleRule(
        _names(item["inviters"], "inviters"),
        _names(item["scopes"], "scopes"),
        shared,
        given,
    )


def parse_declaration(raw: object) -> Declaration:
    """`{"invitable": {<role>: {inviters, scopes, sharedLink?}}, "joinFields"?: {<role>:
    [<field>]}, "joined": <operation>}`, or `ValueError` (`invalid_declaration`)."""
    keys = {"invitable", "joinFields", "joined"}
    if not isinstance(raw, Mapping) or not {"invitable", "joined"} <= set(raw) <= keys:
        raise _invalid("invitations take invitable, joinFields and joined")
    item = cast(Mapping[str, object], raw)
    invitable, fields = item["invitable"], item.get("joinFields", {})
    if not isinstance(invitable, Mapping) or not invitable:
        raise _invalid("invitable names no role")
    if not isinstance(fields, Mapping):
        raise _invalid("joinFields is not an object")
    roles = cast(Mapping[str, object], invitable)
    given = cast(Mapping[str, object], fields)
    if not set(given) <= set(roles):
        raise _invalid("joinFields names a role that is not invitable")
    joined = item["joined"]
    if not isinstance(joined, str) or not joined:
        raise _invalid("joined is not an operation name")
    _names(list(roles), "invitable")
    parsed = {role: _role(rule, given.get(role)) for role, rule in roles.items()}
    try:
        Rules(parsed, timedelta(days=1), 1)
    except ValueError as error:
        raise _invalid(str(error)) from None
    return Declaration(parsed, joined)


def _whole(value: object, top: int) -> int | None:
    if type(value) is not int or not 1 <= value <= top:
        return None
    return value


def parse_allowance(raw: object) -> Allowance | None:
    """`{"enabled": true, "maxLifetimeDays": <1..365>, "maxUses": <1..10000>}`; None when
    the operator turned invitations off. Anything else is `ValueError`."""
    keys = {"enabled", "maxLifetimeDays", "maxUses"}
    if not isinstance(raw, Mapping) or set(raw) != keys:
        raise ValueError(
            "access.invitations takes enabled, maxLifetimeDays and maxUses"
        )
    item = cast(Mapping[str, object], raw)
    days = _whole(item["maxLifetimeDays"], MAX_LIFETIME_DAYS)
    uses = _whole(item["maxUses"], MAX_USES)
    if not isinstance(item["enabled"], bool) or days is None or uses is None:
        raise ValueError("access.invitations has an invalid value")
    return Allowance(timedelta(days=days), uses) if item["enabled"] else None


def rules(declaration: Declaration, allowance: Allowance) -> Rules:
    return Rules(declaration.roles, allowance.max_lifetime, allowance.max_uses)


def check_release(
    declaration: Declaration,
    *,
    roles: Collection[str],
    operations: Mapping[str, Operation],
    kinds: Collection[str],
    actions: Collection[str],
) -> None:
    """Refuse a declaration the release does not match: every role it names is a release role,
    every scope kind is an entitlement kind and `invite` an entitlement action (CONTRACT-035),
    and `joined` is a mutation that declares no resource and that a batch actor may run."""
    for role, rule in declaration.roles.items():
        if role not in roles or not rule.inviters <= set(roles):
            raise _invalid(f"{role} or its inviters are not roles of the release")
        if not rule.scope_kinds <= set(kinds):
            raise _invalid(f"{role} names a scope kind entitlements do not declare")
    if INVITE not in actions:
        raise _invalid("entitlements do not declare the invite action")
    joined = operations.get(declaration.joined)
    if (
        joined is None
        or not joined.mutation
        or joined.resource is not None
        or joined.person_only
    ):
        raise _invalid("joined is not a mutation a batch actor may run")
