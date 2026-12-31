from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

from batten.capabilities import DirectoryBindingConfig
from batten.directory import GroupIdentity, UserIdentity
from batten.directory.memory import FixturePerson, MemoryIdentityDirectory


def people_directory(
    people: Mapping[str, Mapping[str, object]],
    memberships: Mapping[str, Collection[str]],
    job_subject: str | None,
    revoked: Collection[str],
) -> DirectoryBindingConfig:
    found: list[FixturePerson] = []
    for subject, entry in people.items():
        if subject != job_subject:
            profile = entry.get("profile")
            name = profile.get("name") if isinstance(profile, Mapping) else None
            groups = [g for g, held in memberships.items() if subject in held]
            found.append(_person(subject, name, groups, entry))
    return _bound(found, memberships, revoked)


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
