"""The local host's identity directory, filled from the people and groups it already has
(CONTRACT-036). A group's name is its id, as it is for entitlements."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from batten.capabilities import DirectoryBindingConfig
from batten.contracts import Actor
from batten.directory import GroupIdentity, UserIdentity
from batten.directory.memory import FixturePerson, MemoryIdentityDirectory

from ._release_entitlements import fixture_groups


def people_directory(
    people: Mapping[str, Mapping[str, object]],
    memberships: Mapping[str, Collection[str]],
    job_subject: str | None,
    revoked: Collection[str],
) -> DirectoryBindingConfig:
    """From an application's `people` and `memberships`. What jobs run as is not a person."""
    found: list[FixturePerson] = []
    for subject, entry in people.items():
        if subject != job_subject:
            profile = entry.get("profile")
            name = profile.get("name") if isinstance(profile, Mapping) else None
            groups = [g for g, held in memberships.items() if subject in held]
            found.append(_person(subject, name, groups, entry))
    return _bound(found, memberships, revoked)


def actors_directory(
    actors: Mapping[str, Mapping[str, Any]], revoked: Collection[str]
) -> DirectoryBindingConfig:
    """From a prepared release's fixture actors and the groups each one declares."""
    found = [
        _person(id, actor.get("name"), fixture_groups(actors, Actor(id)), actor)
        for id, actor in actors.items()
    ]
    return _bound(found, {g for person in found for g in person.groups}, revoked)


def _person(
    subject: str, name: object, groups: Iterable[str], entry: Mapping[str, object]
) -> FixturePerson:
    shown = name if isinstance(name, str) else None
    identity = UserIdentity(subject, subject, subject, shown, True)
    return FixturePerson(identity, tuple(groups), str(entry.get("directory", "self")))


def _bound(
    people: Iterable[FixturePerson], groups: Iterable[str], revoked: Collection[str]
) -> DirectoryBindingConfig:
    directory = MemoryIdentityDirectory(
        people, [GroupIdentity(g, g) for g in groups], revoked
    )
    return DirectoryBindingConfig(directory, directory.own_id)
