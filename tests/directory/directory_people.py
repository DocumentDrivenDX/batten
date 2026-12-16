"""The shared fixture: fabricated people and groups that every directory provider is built from."""

from __future__ import annotations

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
