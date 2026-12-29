from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Set
from pathlib import Path
from typing import Any, cast

from batten.contracts import WORKSPACE_PERSON
from batten.hosting.local.artifacts import Companion

SERVICE = re.compile(r"service-principal:([A-Za-z0-9-]{8,64})")
GROUP_KEY = WORKSPACE_PERSON
"""A person whom a group admits has this prefix and their workspace user id as their key."""


def user_id(subject: str) -> str:
    return subject.split("@")[0]


def workspaces(people: Iterable[Mapping[str, object]]) -> frozenset[str]:
    return frozenset(
        str(p["id"]).split("@", 1)[1] for p in people if "@" in str(p["id"])
    )


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def bounded(path: Path, limit: int = 1_048_576) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"artifact exceeds byte limit: {path.name}")
    return raw


def object_fields(value: object, fields: str, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise ValueError(f"unsupported {label}")
    return cast(dict[str, Any], value)


def pin(identifier: str, raw: bytes) -> dict[str, str]:
    return {"id": identifier, "sha256": digest(raw)}


def principals(
    env: dict[str, Any],
    declared: Set[str],
    companions: Iterable[Companion] = (),
    *,
    admitting: bool = False,
) -> dict[str, dict[str, Any]]:
    """The roster: each identity binding, and each bound companion (SD-023) as principal
    `companion:<id>`, with the roles the environment assigns them. With `admitting`, a group
    admits people too, so it may name nobody."""
    given = env["access"]
    invited = (
        " invitations" if isinstance(given, dict) and "invitations" in given else ""
    )
    access = object_fields(given, "use manage" + invited, "access policy")
    entries = access["use"]
    if (
        access["manage"] != []
        or not isinstance(entries, list)
        or not (entries or admitting)
        or any(not isinstance(entry, str) for entry in entries)
    ):
        raise ValueError("expected explicit application users")
    keys = env["identityBindings"]
    if not isinstance(keys, list) or not isinstance(env["roles"], list):
        raise ValueError("invalid identity bindings or roles")
    people: dict[str, dict[str, Any]] = {}
    seen_subjects: set[str] = set()
    for item in keys:
        binding = object_fields(item, "principal subject key", "identity binding")
        principal, subject, key = (binding[k] for k in ("principal", "subject", "key"))
        if (
            not isinstance(principal, str)
            or not isinstance(subject, str)
            or not identity_form(principal, subject)
            or not isinstance(key, str)
            or not key
            or len(key) > 256
            or principal in people
            or subject in seen_subjects
        ):
            raise ValueError("invalid or duplicate user identity binding")
        seen_subjects.add(subject)
        email = "" if SERVICE.fullmatch(principal) else principal.removeprefix("user:")
        people[principal] = {
            "id": subject,
            "key": key,
            "email": email,
            "name": email or principal,
            "roles": [],
        }
    if sorted(p for p in people if p.startswith("user:")) != sorted(entries):
        raise ValueError("identity bindings must match allowed users")
    for companion in companions:
        people[companion.principal] = {
            "id": companion.principal,
            "key": companion.id,
            "email": "",
            "name": companion.id,
            "roles": [],
        }
    assign_roles(people, declared, env["roles"])
    if any(not p["roles"] for p in people.values()):
        raise ValueError("allowed user has no declared role")
    if admitting:
        _check_keys(people)
    return people


def _check_keys(people: dict[str, dict[str, Any]]) -> None:
    for entry in people.values():
        key = entry["key"]
        if key.startswith(GROUP_KEY) and key != GROUP_KEY + user_id(entry["id"]):
            raise ValueError("a roster key names another person's workspace user id")


def group_roles(env: dict[str, Any], declared: Set[str]) -> dict[str, frozenset[str]]:
    entries = env.get("groupRoles", [])
    if not isinstance(entries, list):
        raise ValueError("invalid group roles")
    mapping: dict[str, frozenset[str]] = {}
    for item in entries:
        entry = object_fields(
            item,
            "group roles"
            + (" admit" if isinstance(item, dict) and "admit" in item else ""),
            "group role assignment",
        )
        group, roles = entry["group"], entry["roles"]
        if (
            not isinstance(group, str)
            or re.fullmatch(r"[0-9]{1,32}", group) is None
            or group in mapping
            or not isinstance(roles, list)
            or not roles
            or any(not isinstance(role, str) or role not in declared for role in roles)
            or entry.get("admit", True) is not True
        ):
            raise ValueError("invalid or duplicate group role assignment")
        mapping[group] = frozenset(roles)
    return mapping


def admitting_groups(env: dict[str, Any]) -> frozenset[str]:
    entries = env.get("groupRoles")
    return frozenset(
        entry["group"]
        for entry in (entries if isinstance(entries, list) else ())
        if isinstance(entry, dict)
        and entry.get("admit") is True
        and isinstance(entry.get("group"), str)
    )


def identity_form(principal: str, subject: str) -> bool:
    if re.fullmatch(r"user:[^\s@,:]+@[^\s@,:]+", principal):
        return re.fullmatch(r"[0-9]+@[0-9]+", subject) is not None
    service = SERVICE.fullmatch(principal)
    return service is not None and service[1] == subject


def assign_roles(
    people: dict[str, dict[str, Any]], declared: Set[str], assignments: list[Any]
) -> None:
    assigned: set[str] = set()
    for item in assignments:
        assignment = object_fields(item, "role principals", "role assignment")
        role, members = assignment["role"], assignment["principals"]
        if (
            not isinstance(role, str)
            or role not in declared
            or role in assigned
            or not isinstance(members, list)
        ):
            raise ValueError("unknown or duplicate role assignment")
        assigned.add(role)
        for member in members:
            if (
                not isinstance(member, str)
                or member not in people
                or role in people[member]["roles"]
            ):
                raise ValueError("invalid or duplicate role member")
            people[member]["roles"].append(role)
