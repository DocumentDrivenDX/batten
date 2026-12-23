from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import ExecutionScope, recorded

from ._authority import Capture, ScopeAuthority, ScopeGate

OPERATION = "people:read:roster"
MAX_SUBJECT_BYTES = 512


class PeopleError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Person:
    subject: str
    roles: frozenset[str]
    roles_complete: bool


class Roster(Protocol):
    async def person(self, subject: str) -> Person | None: ...


class PeopleContext(Protocol):
    async def person(self, subject: str) -> Person | None: ...


@dataclass(frozen=True)
class PeopleBindingConfig:
    roster: Roster


def parse_people(raw: object) -> bool:
    if not isinstance(raw, Mapping) or dict(raw) != {"operations": ["read"]}:
        raise PeopleError("invalid_request", "people")
    return True


class _BatchAuthority(ScopeAuthority):
    def __init__(
        self, declared: bool, gate: ScopeGate, scope: ExecutionScope, capture: Capture
    ) -> None:
        super().__init__(gate, scope, capture, PeopleError)
        self._declared, self._kind = declared, scope.principal.kind

    async def check(self, operation: str) -> None:
        if not self._declared:
            raise PeopleError("not_declared", operation)
        if self._kind != "batch":
            raise PeopleError("permission_denied", operation)
        await super().check(operation)


class PeopleWiring:
    def __init__(
        self,
        settings: Mapping[str, object],
        binding: PeopleBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self._declared = "people" in settings and parse_people(settings["people"])
        self._binding, self._gate, self._capture = binding, gate, capture

    def admit(self) -> None:
        if self._declared and self._binding is None:
            raise PeopleError("capability_unavailable")

    async def person(self, scope: ExecutionScope, subject: str) -> Person | None:

        async def call() -> Person | None:
            if (
                not isinstance(subject, str)
                or not 0 < len(subject.encode(errors="replace")) <= MAX_SUBJECT_BYTES
            ):
                raise PeopleError("invalid_request", "subject")
            if self._binding is None:
                raise PeopleError("capability_unavailable")
            try:
                return await self._binding.roster.person(subject)
            except Exception as error:
                lasting = isinstance(error, PeopleError) and error.code == "not_known"
                raise PeopleError("not_known" if lasting else "unavailable") from None

        authority = _BatchAuthority(self._declared, self._gate, scope, self._capture)
        return await recorded(authority, OPERATION, False, call, PeopleError)
