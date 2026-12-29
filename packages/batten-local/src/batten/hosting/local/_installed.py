from __future__ import annotations

from collections.abc import Iterator, Mapping

from batten.contracts import InstalledPerson


class InstalledPeople(Mapping[str, InstalledPerson]):
    """The map an application's `execution` receives. It is filled when the host opens, before
    any call, because only then is the installation's profile and every person's id known."""

    def __init__(self) -> None:
        self._found: dict[str, InstalledPerson] = {}

    def fill(self, found: Mapping[str, InstalledPerson]) -> None:
        self._found = dict(found)

    def __getitem__(self, role: str) -> InstalledPerson:
        return self._found[role]

    def __iter__(self) -> Iterator[str]:
        return iter(self._found)

    def __len__(self) -> int:
        return len(self._found)


__all__ = ["InstalledPeople"]
