from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

LOG = logging.getLogger("batten.hosting")

Grants = dict[str, frozenset[str] | None]


def action_grants(doc: Mapping[str, Any]) -> Grants:
    grants: Grants = {}
    for module in doc.get("modules", []):
        actions = module.get("extensions", {}).get("umf.actions", {}).get("actions", [])
        for action in actions:
            if "authorization" in action:
                grants[action["id"]] = _roles(action["authorization"])
    return grants


def _roles(authorization: object) -> frozenset[str] | None:
    kind = authorization.get("kind") if isinstance(authorization, dict) else None
    if kind == "policy":
        return None
    roles = authorization.get("roles") if isinstance(authorization, dict) else None
    if (
        kind != "roles"
        or not isinstance(roles, list)
        or not all(isinstance(r, str) for r in roles)
    ):
        raise ValueError("invalid action authorization")
    return frozenset(roles)


def named_roles(roles: object) -> frozenset[str]:
    return _roles({"kind": "roles", "roles": roles}) or frozenset()


def role_grant(authorization: object) -> frozenset[str]:
    roles = _roles(authorization)
    if not roles:
        raise ValueError("a table operation's authorization must name roles")
    return roles


def may_call(
    grants: Mapping[str, frozenset[str] | None], operation: str, roles: Iterable[object]
) -> bool:
    if operation not in grants:
        return False
    needed = grants[operation]
    return needed is None or not needed.isdisjoint(roles)


def refused_operations(
    operations: Sequence[str], grants: Mapping[str, object]
) -> tuple[str, ...]:
    return tuple(name for name in operations if name not in grants)


def refusal_notice(
    operations: Sequence[str], grants: Mapping[str, object]
) -> str | None:
    refused = refused_operations(operations, grants)
    if not refused:
        return None
    return (
        "these actions declare no authorization, so every call to them is refused: "
        + ", ".join(refused)
    )


def warn_refused(operations: Sequence[str], grants: Mapping[str, object]) -> None:
    notice = refusal_notice(operations, grants)
    if notice is not None:
        LOG.warning("%s", notice)


__all__ = [
    "Grants",
    "action_grants",
    "may_call",
    "named_roles",
    "refusal_notice",
    "role_grant",
    "warn_refused",
]
