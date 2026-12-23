"""Who may call each action of a prepared release. Every host that serves one uses this map."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

LOG = logging.getLogger("batten.hosting")

# Roles that may call an action. None: the host does not narrow it by role, because something
# behind it decides: a policy in the worker, or UMF's row rules under an application's own code.
Grants = dict[str, frozenset[str] | None]


def action_grants(doc: Mapping[str, Any]) -> Grants:
    """The authorization each action declares, by operation id.

    `roles` maps to that set. `policy` maps to None: the host cannot evaluate it without the
    worker's data, so the call reaches the worker, which decides. An action that declares no
    `authorization` is absent, and an absent operation is refused (CONTRACT-035 rule 7).
    Anything else is not a declaration UMF defines, and refuses the release."""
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
    """The roles an application's own operation names. An empty list allows nobody."""
    return _roles({"kind": "roles", "roles": roles}) or frozenset()


def role_grant(authorization: object) -> frozenset[str]:
    """The roles a table operation declares. A policy needs a worker, and tables have none."""
    roles = _roles(authorization)
    if not roles:
        raise ValueError("a table operation's authorization must name roles")
    return roles


def may_call(
    grants: Mapping[str, frozenset[str] | None], operation: str, roles: Iterable[object]
) -> bool:
    """Whether the host admits a call before any hook or worker runs. An action that names
    roles needs one of them; one with a policy passes, because only the worker can decide."""
    if operation not in grants:
        return False
    needed = grants[operation]
    return needed is None or not needed.isdisjoint(roles)


def refused_operations(
    operations: Sequence[str], grants: Mapping[str, object]
) -> tuple[str, ...]:
    """The declared operations nobody may call, in declaration order."""
    return tuple(name for name in operations if name not in grants)


def refusal_notice(
    operations: Sequence[str], grants: Mapping[str, object]
) -> str | None:
    """One line for the operator that names every operation the release cannot run."""
    refused = refused_operations(operations, grants)
    if not refused:
        return None
    return (
        "these actions declare no authorization, so every call to them is refused: "
        + ", ".join(refused)
    )


def warn_refused(operations: Sequence[str], grants: Mapping[str, object]) -> None:
    """Say it once when a host starts, because the refusal itself only says `denied`."""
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
