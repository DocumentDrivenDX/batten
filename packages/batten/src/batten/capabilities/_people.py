"""Asking about another person: a batch actor reads one entry of the host's roster.

A run acts as the application, so it cannot learn from its own actor whether somebody else is
still admitted. This answers that question, and grants nothing: an answer is not an actor."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from batten.contracts import ExecutionScope, recorded

from ._authority import Capture, ScopeAuthority, ScopeGate

OPERATION = "people:read:roster"
MAX_SUBJECT_BYTES = 512


class PeopleError(Exception):
    """A refusal with a stable code: `not_declared`, `permission_denied`, `invalid_request`,
    `capability_unavailable`, `audit_unavailable`, `unavailable` when the host could not answer,
    or `not_known` when it can never answer for this person, because a group may admit them and
    only their own sign-in shows their groups. None of them says that the person is not
    admitted."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Person:
    """Somebody the roster admits. When `roles_complete` is false the person may hold roles
    that are not listed, so a missing role proves nothing."""

    subject: str
    roles: frozenset[str]
    roles_complete: bool


class Roster(Protocol):
    """The host's people. Raise when the answer is not known; never return None for that.
    `PeopleError("not_known")` reaches the hook as it is, and anything else as `unavailable`."""

    async def person(self, subject: str) -> Person | None:
        """The person, or None when the roster does not admit them."""
        ...


class PeopleContext(Protocol):
    """The part of a hook's context that asks about a person."""

    async def person(self, subject: str) -> Person | None:
        """Whether the host still admits `subject`, for a batch actor only. None means the
        roster does not admit them; `PeopleError` means there is no answer."""
        ...


@dataclass(frozen=True)
class PeopleBindingConfig:
    """Host configuration: the roster that answers."""

    roster: Roster


def parse_people(raw: object) -> bool:
    """`{"operations": ["read"]}`, the only declaration there is."""
    if not isinstance(raw, Mapping) or dict(raw) != {"operations": ["read"]}:
        raise PeopleError("invalid_request", "people")
    return True


class _BatchAuthority(ScopeAuthority):
    """Only a declared use by a batch actor, on top of the live scope and the ledger."""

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
    """The declaration and the host's roster."""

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
        """The audit names this capability, never who was asked about or the answer."""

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
