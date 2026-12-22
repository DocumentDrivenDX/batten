"""The groups a prepared worker sees for a person (SD-022 slice 1): `groupNames` in the approved
environment, and the view of the people whose entries carry them.

`user.groups` holds the SCIM id of every group the workspace's `Me` named, and the names the
operator allows, in one sorted list without duplicates: the `name` of each listed group, or
with `"workspace"` the display name of every group. A stored id matches on both hosts, and so
does a name the release's rules use."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any, Protocol

WORKSPACE = "workspace"
GroupNames = Mapping[str, str] | str | None
"""None: no `groups` attribute. `"workspace"`: display names. Else SCIM id to name."""
MAX_GROUPS = 1000
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_ID = re.compile(r"[0-9]{1,32}")


def group_names(env: Mapping[str, Any]) -> GroupNames:
    """`groupNames` from the approved environment: absent, `"workspace"`, or a list of
    `{group, name}` whose ids and names are each unique."""
    if "groupNames" not in env:
        return None
    listed = env["groupNames"]
    if listed == WORKSPACE:
        return WORKSPACE
    if not isinstance(listed, list):
        raise ValueError("invalid group names")
    names: dict[str, str] = {}
    for item in listed:
        if not isinstance(item, dict) or set(item) != {"group", "name"}:
            raise ValueError("invalid group names")
        group, name = item["group"], item["name"]
        if (
            not isinstance(group, str)
            or not isinstance(name, str)
            or _ID.fullmatch(group) is None
            or _NAME.fullmatch(name) is None
            or group in names
            or name in names.values()
        ):
            raise ValueError("invalid or duplicate group name")
        names[group] = name
    return names


def displays(listed: object) -> dict[str, str] | None:
    """The SCIM `groups` of `Me` as `{id: display}`, or None when the list is not well formed
    or longer than `MAX_GROUPS`. A display that is missing or not a string is an empty one."""
    if (
        not isinstance(listed, list)
        or len(listed) > MAX_GROUPS
        or any(
            not isinstance(g, dict) or not isinstance(g.get("value"), str)
            for g in listed
        )
    ):
        return None
    return {
        g["value"]: d if isinstance(d := g.get("display"), str) else "" for g in listed
    }


def _shown(display: str) -> bool:
    """A display name the `workspace` form passes: printable, at most 256 bytes, not empty and
    not all digits, so it can never equal an id."""
    return (
        display.isprintable()
        and 0 < len(display.encode()) <= 256
        and not display.isdigit()
    )


def worker_groups(names: GroupNames, groups: Mapping[str, str]) -> list[str]:
    """What the worker sees as `user.groups` for a person in `groups` (`{id: display}`)."""
    if names is None:
        return []
    if names == WORKSPACE:
        shown = {d for d in groups.values() if _shown(d)}
    else:
        assert not isinstance(names, str)
        shown = {names[g] for g in groups if g in names}
    return sorted({*groups, *shown})


def without_reads(
    people: Mapping[str, Mapping[str, Any]], names: GroupNames
) -> Mapping[str, Mapping[str, Any]]:
    """The roster for a process that reads nobody's groups, such as a job: with `groupNames`,
    every entry has an empty `groups`, as the batch actor does."""
    if names is None:
        return people
    return {s: {**e, "attributes": {"groups": []}} for s, e in people.items()}


class _Held(Protocol):
    def entry(self, subject: str) -> dict[str, Any] | None: ...

    def subjects(self) -> list[str]: ...


class _Invited(Protocol):
    @property
    def held(self) -> _Held: ...


class _Identities(Protocol):
    """What `EffectivePeople` reads of `DatabricksPersonIdentities`."""

    @property
    def people(self) -> Mapping[str, Mapping[str, object]]: ...

    @property
    def guests(self) -> _Held: ...

    @property
    def invited(self) -> _Invited | None: ...

    def effective(self, subject: str, entry: Mapping[str, Any]) -> dict[str, Any]: ...


def _subjects(found: _Identities) -> list[str]:
    invited = [] if found.invited is None else found.invited.held.subjects()
    return [*found.people, *found.guests.subjects(), *invited]


class EffectivePeople(Mapping[str, dict[str, Any]]):
    """A read-only view of the roster whose entries carry effective roles, and of the people a
    group or an invitation admitted. With `groupNames`, each entry also carries `attributes.groups`."""

    def __init__(self, identities: _Identities) -> None:
        self._identities = identities

    def __getitem__(self, subject: str) -> dict[str, Any]:
        found = self._identities
        invited = found.invited
        entry = (
            found.people.get(subject)
            or found.guests.entry(subject)
            or (invited.held.entry(subject) if invited is not None else None)
        )
        if entry is None:
            raise KeyError(subject)
        return found.effective(subject, entry)

    def __iter__(self) -> Iterator[str]:
        return iter(_subjects(self._identities))

    def __len__(self) -> int:
        return len(_subjects(self._identities))


__all__ = [
    "MAX_GROUPS",
    "WORKSPACE",
    "EffectivePeople",
    "GroupNames",
    "displays",
    "group_names",
    "without_reads",
    "worker_groups",
]
