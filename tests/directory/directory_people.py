"""The shared fixture: fabricated people and groups that every directory provider is built from."""

from __future__ import annotations

from dataclasses import dataclass

from batten.contracts import Actor
from batten.directory import GroupIdentity, UserIdentity
from batten.directory.memory import FixturePerson

CROWD = 1005
"""More people than one listing reads."""


def person(
    id: str, name: str, *groups: str, view: str = "self", active: bool = True
) -> FixturePerson:
    """Ids, subjects, logins and display names all differ, so a mix-up shows."""
    login = f"{name.split()[0].lower()}@example.com"
    identity = UserIdentity(id, f"user:{login}", login, name, active)
    return FixturePerson(identity, groups, view)


ADA = person("1001", "Ada Admin", "g-100", "g-300", view="all")
SAM = person("1002", "Sam Plain", "g-200", "g-300")
KIM = person("1003", "Kim Left", "g-200", active=False)
TWIN = person("g-300", "Twin Person", "g-200")
"""A person whose id is also a group's id."""
BARE = FixturePerson(UserIdentity("1004"), ("g-200",))
"""Somebody the directory says nothing about beyond an id."""

NAMED = (ADA, SAM, KIM, TWIN, BARE)
PEOPLE = (
    *NAMED,
    *(person(f"c-{n:04}", f"crowd{n:04} Member", "g-900") for n in range(CROWD)),
)
GROUPS = (
    GroupIdentity("g-100", "Admins"),
    GroupIdentity("g-200", "Reviewers"),
    GroupIdentity("g-300", "Everyone Named"),
    GroupIdentity("g-400", "Empty Review Board"),
    GroupIdentity("g-900", "The Crowd"),
)


def actor(of: FixturePerson) -> Actor:
    assert of.identity.subject is not None
    return Actor(of.identity.subject, session=f"{of.identity.id}@1")


@dataclass(frozen=True)
class Cast:
    """Who is who in one directory. A host that has fewer names for a person or a group than the
    shared fixture says here what its directory must answer."""

    ada: FixturePerson
    sam: FixturePerson
    kim: FixturePerson
    twin: FixturePerson
    bare: FixturePerson
    groups: tuple[GroupIdentity, ...]
    """The admins, the reviewers, everyone named, an empty group if there can be one, and last
    the crowd."""

    @property
    def named(self) -> tuple[FixturePerson, ...]:
        return self.ada, self.sam, self.kim, self.twin, self.bare

    @property
    def group_ids(self) -> list[str]:
        return [group.id for group in self.groups]


SHARED = Cast(*NAMED, GROUPS)


def _local(of: FixturePerson) -> FixturePerson:
    """The same person on the local host: one name is the id, the subject and the login, and a
    group's name is its id."""
    one = of.identity
    names = {g.id: str(g.display_name) for g in GROUPS}
    key = names.get(one.id) or one.login or one.id  # Twin still has a group's id
    identity = UserIdentity(key, key, key, one.display_name, of is not KIM)
    return FixturePerson(identity, tuple(names[g] for g in of.groups), of.view)


LOCAL_PEOPLE = tuple(_local(p) for p in PEOPLE)
LOCAL = Cast(
    *LOCAL_PEOPLE[: len(NAMED)],
    tuple(GroupIdentity(str(g.display_name), g.display_name) for g in GROUPS),
)
