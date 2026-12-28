"""The map of installed people a host hands an application's `execution`, for tests that build
the execution themselves."""

from __future__ import annotations

from collections.abc import Mapping

from batten.contracts import WORKSPACE_PERSON, InstalledPerson


def installed(roles: Mapping[str, str]) -> dict[str, InstalledPerson]:
    """`roles` maps each native role to its person's login."""
    return {
        role: InstalledPerson(f"{WORKSPACE_PERSON}{1000 + number}", login)
        for number, (role, login) in enumerate(roles.items())
    }
