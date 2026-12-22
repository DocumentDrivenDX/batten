"""Invitations from an application's own operations (SD-034, 5.3 and 5.7).

An operation may invite people into a role the release declares invitable, within the
operator's ceilings, and revoke, list and remove. Each call needs the caller to be entitled to
the scope with action `invite` (CONTRACT-035), and is audited with the invitation's id and role,
never its link or address."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol, TypeVar

from batten.contracts import Actor, ExecutionScope, outcome_of, recorded
from batten.entitlements import Decision
from batten.invitations import (
    INVITE,
    Allowance,
    Created,
    Declaration,
    Invitation,
    InvitationError,
    Person,
    Request,
    Scope,
    Store,
    parse_declaration,
    plan,
    rules,
)

from ._authority import Capture, ScopeAuthority, ScopeGate

GUARD = "invitations:admit:people"
MAX_TEXT_BYTES = 512
T = TypeVar("T")


@dataclass(frozen=True)
class Caller:
    """The person calling, as the host signed them in, and the roles it gives them."""

    person: Person
    roles: frozenset[str]


class Entitled(Protocol):
    """`batten.entitlements.Entitlements` answers this."""

    async def decide(
        self,
        actor: Actor,
        action: str,
        kind: str,
        id: str,
        *,
        scope: ExecutionScope | None = None,
    ) -> Decision: ...


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class InvitationsBindingConfig:
    """Host configuration. `allowance` is the operator's `access.invitations`, None when
    invitations are off. `caller` says who a person actor is, or None when the host cannot."""

    store: Store
    entitlements: Entitled
    caller: Callable[[Actor], Awaitable[Caller | None]]
    allowance: Allowance | None = None
    clock: Callable[[], datetime] = field(default=_now)


class Invitations(Protocol):
    """`context.invitations()`. Refusals are `InvitationError`: `not_declared`, `not_enabled`,
    `capability_unavailable`, `permission_denied`, `invalid_request`, an entitlement refusal
    (`not_entitled`, `excluded`, `entitlement_unavailable`), `audit_unavailable`, `uncertain`,
    or one of `plan`'s."""

    async def create(
        self,
        role: str,
        scope: Scope,
        *,
        lifetime: timedelta,
        email: str | None = None,
        uses: int = 1,
    ) -> Created:
        """A new invitation. `Created.token` is its link token, returned only here: send it or
        show it. A person creates; `email` is required for one use and absent for a shared
        link."""
        ...

    async def revoke(self, id: str) -> Invitation:
        """Stop new joins. The people who joined stay admitted until removed."""
        ...

    async def list(self, scope: Scope) -> tuple[Invitation, ...]: ...

    async def remove(self, person: str, scope: Scope) -> int:
        """End the live admissions of the permanent id `person` to `scope`, and say how many."""
        ...


class InvitationsContext(Protocol):
    """The part of a hook's context that invites people."""

    def invitations(self) -> Invitations: ...


class _Authority(ScopeAuthority):
    """Every call needs the declaration, the operator's allowance and one permission."""

    def __init__(
        self,
        declared: bool,
        allowed: bool,
        gate: ScopeGate,
        scope: ExecutionScope,
        capture: Capture,
    ) -> None:
        super().__init__(gate, scope, capture, lambda code, _: InvitationError(code))
        self._declared, self._allowed = declared, allowed

    async def check(self, operation: str) -> None:
        if not self._declared:
            raise InvitationError("not_declared")
        if not self._allowed:
            raise InvitationError("not_enabled")
        await super().check(GUARD)


def _text(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or not 0 < len(value.encode()) <= MAX_TEXT_BYTES
    ):
        raise InvitationError("invalid_request")
    return value


def _scope(value: object) -> Scope:
    if not isinstance(value, Scope):
        raise InvitationError("invalid_request")
    return Scope(_text(value.kind), _text(value.id))


class _Client:
    def __init__(self, wiring: InvitationsWiring, scope: ExecutionScope) -> None:
        self._wiring, self._scope = wiring, scope

    def _binding(self) -> InvitationsBindingConfig:
        binding = self._wiring.binding
        if binding is None:
            raise InvitationError("capability_unavailable")
        return binding

    async def _run(
        self,
        operation: str,
        mutation: bool,
        call: Callable[[], Awaitable[T]],
        said: Callable[[T], str],
    ) -> T:
        found: list[T] = []

        async def run() -> T:
            result = await call()
            found.append(result)
            return result

        def outcome(error: BaseException | None) -> str:
            return outcome_of(error) if error or not found else said(found[0])

        wiring = self._wiring
        authority = _Authority(
            wiring.declaration is not None,
            wiring.binding is not None and wiring.binding.allowance is not None,
            wiring.gate,
            self._scope,
            wiring.capture,
        )
        return await recorded(
            authority,
            operation,
            mutation,
            run,
            lambda code, _: InvitationError(code),
            outcome,
        )

    async def _entitled(self, scope: Scope) -> None:
        actor = self._scope.principal
        found = await self._binding().entitlements.decide(
            actor, INVITE, scope.kind, scope.id, scope=self._scope
        )
        if not found.allowed:
            raise InvitationError(found.reason)

    async def create(
        self,
        role: str,
        scope: Scope,
        *,
        lifetime: timedelta,
        email: str | None = None,
        uses: int = 1,
    ) -> Created:
        async def call() -> Created:
            binding, actor = self._binding(), self._scope.principal
            name, target = _text(role), _scope(scope)
            if (
                not isinstance(lifetime, timedelta)
                or type(uses) is not int
                or not (email is None or isinstance(email, str))
            ):
                raise InvitationError("invalid_request")
            if actor.kind != "person":
                raise InvitationError("permission_denied")
            caller = await binding.caller(actor)
            if caller is None or caller.person.subject != actor.subject:
                raise InvitationError("permission_denied")
            await self._entitled(target)
            declaration, allowance = self._wiring.declaration, binding.allowance
            if declaration is None or allowance is None:
                raise InvitationError("not_enabled")
            made = plan(
                rules(declaration, allowance),
                caller.person,
                caller.roles,
                Request(name, target, lifetime, email, uses),
                binding.clock(),
            )
            await binding.store.add(made.invitation)
            return made

        return await self._run(
            "invitations:create",
            True,
            call,
            lambda made: (
                f"ok invitation={made.invitation.id} role={made.invitation.role}"
            ),
        )

    async def revoke(self, id: str) -> Invitation:
        async def call() -> Invitation:
            binding = self._binding()
            found = await binding.store.get(_text(id))
            if found is None:
                raise InvitationError("invitation_unknown")
            await self._entitled(found.scope)
            return await binding.store.revoke(found.id, binding.clock())

        return await self._run(
            "invitations:revoke",
            True,
            call,
            lambda done: f"ok invitation={done.id} role={done.role}",
        )

    async def list(self, scope: Scope) -> tuple[Invitation, ...]:
        async def call() -> tuple[Invitation, ...]:
            target = _scope(scope)
            await self._entitled(target)
            return await self._binding().store.listed(target)

        return await self._run(
            "invitations:list", False, call, lambda found: f"ok count={len(found)}"
        )

    async def remove(self, person: str, scope: Scope) -> int:
        async def call() -> int:
            binding, target = self._binding(), _scope(scope)
            await self._entitled(target)
            return await binding.store.remove(_text(person), target, binding.clock())

        return await self._run(
            "identity:removed", True, call, lambda count: f"ok removed={count}"
        )


class InvitationsWiring:
    """The declaration and the host's store, entitlements and ceilings."""

    def __init__(
        self,
        settings: Mapping[str, object],
        binding: InvitationsBindingConfig | None,
        gate: ScopeGate,
        capture: Capture,
    ) -> None:
        self.declaration: Declaration | None = (
            parse_declaration(settings["invitations"])
            if "invitations" in settings
            else None
        )
        self.binding, self.gate, self.capture = binding, gate, capture

    def admit(self) -> None:
        """A release that declares invitations needs a host that can keep them. The operator
        may still leave them off, and every call is then refused `not_enabled`."""
        if self.declaration is not None and self.binding is None:
            raise InvitationError("capability_unavailable")
        if self.declaration is not None and self.binding and self.binding.allowance:
            rules(self.declaration, self.binding.allowance)

    def build(self, scope: ExecutionScope) -> Invitations:
        return _Client(self, scope)
