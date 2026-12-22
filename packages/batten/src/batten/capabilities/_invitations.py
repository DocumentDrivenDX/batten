"""Invitations from an application's own operations (SD-034, 5.3 and 5.7).

An operation may invite people into a role the release declares invitable, within the
operator's ceilings, and revoke, list and remove. Each call needs the caller to be entitled to
the scope with action `invite` (CONTRACT-035). Every audit row of a call names what it acts on:
the invitation, its role, the scope and, for a removal, the permanent id removed. None holds the
link or an address. The application never sees the secret's hash."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol, TypeVar
from urllib.parse import quote

from batten.contracts import Actor, ExecutionScope, outcome_of, recorded
from batten.entitlements import Decision
from batten.invitations import (
    INVITE,
    Allowance,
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
class InvitationView:
    """An invitation as the application sees it: the host's record without the secret's
    hash. `email` is None for a shared link, and `limit` is its use limit."""

    id: str
    inviter: Person
    role: str
    scope: Scope
    fields: tuple[str, ...]
    email: str | None
    limit: int
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None


@dataclass(frozen=True)
class Issued:
    """A new invitation and its link token, `<id>.<secret>`, returned only once."""

    invitation: InvitationView
    token: str


def _view(found: Invitation) -> InvitationView:
    return InvitationView(
        found.id,
        found.inviter,
        found.role,
        found.scope,
        found.fields,
        found.email,
        found.limit,
        found.created_at,
        found.expires_at,
        found.revoked_at,
    )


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
    (`not_entitled`, `excluded`, `entitlement_unavailable`), `invitation_unknown`,
    `audit_unavailable`, `uncertain`, or one of `plan`'s."""

    async def create(
        self,
        role: str,
        scope: Scope,
        *,
        lifetime: timedelta,
        email: str | None = None,
        uses: int = 1,
    ) -> Issued:
        """A new invitation. `Issued.token` is its link token, returned only here. It travels
        only in a URL fragment, `<app origin>/_batten/join#<token>`, a format batten owns, so
        that no server logs it; send that link or show it, never put the token in a path or
        query. Only the person themself creates, not a job or anybody acting for them; `email`
        is required for one use and absent for a shared link."""
        ...

    async def revoke(self, id: str) -> InvitationView:
        """Stop new joins. The people who joined stay admitted until removed. An id that does
        not exist and one whose scope the caller may not invite to are both
        `invitation_unknown`, so the answer does not say which invitations exist."""
        ...

    async def list(self, scope: Scope) -> tuple[InvitationView, ...]: ...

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
        about: str,
    ) -> None:
        super().__init__(gate, scope, capture, lambda code, _: InvitationError(code))
        self._declared, self._allowed, self._about = declared, allowed, about

    async def check(self, operation: str) -> None:
        if not self._declared:
            raise InvitationError("not_declared")
        if not self._allowed:
            raise InvitationError("not_enabled")
        await super().check(GUARD)

    async def observe(self, operation: str, outcome: str, mutation: bool) -> None:
        """Every row of the call, refusals included, names what the call was about."""
        await super().observe(operation, f"{outcome} {self._about}", mutation)


class _Masked(InvitationError):
    """`invitation_unknown` to the caller, with the real reason kept for the audit row."""

    def __init__(self, real: str) -> None:
        super().__init__("invitation_unknown")
        self.real = real


def _said(value: object) -> str:
    """A value the caller gave, safe in one audit field whatever it holds."""
    if not isinstance(value, str) or not 0 < len(value) <= MAX_TEXT_BYTES:
        return "-"
    return quote(value, safe="")


def _where(scope: object) -> str:
    if not isinstance(scope, Scope):
        return "scope=-"
    return f"scope={_said(scope.kind)}:{_said(scope.id)}"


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
        about: str,
        call: Callable[[], Awaitable[T]],
        said: Callable[[T], str],
    ) -> T:
        found: list[T] = []

        async def run() -> T:
            result = await call()
            found.append(result)
            return result

        def outcome(error: BaseException | None) -> str:
            if isinstance(error, _Masked):
                return error.real
            return outcome_of(error) if error or not found else f"ok {said(found[0])}"

        wiring = self._wiring
        authority = _Authority(
            wiring.declaration is not None,
            wiring.binding is not None and wiring.binding.allowance is not None,
            wiring.gate,
            self._scope,
            wiring.capture,
            about,
        )
        return await recorded(
            authority,
            operation,
            operation != "invitations:list",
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
    ) -> Issued:
        async def call() -> Issued:
            binding, actor = self._binding(), self._scope.principal
            name, target = _text(role), _scope(scope)
            if (
                not isinstance(lifetime, timedelta)
                or type(uses) is not int
                or not (email is None or isinstance(email, str))
            ):
                raise InvitationError("invalid_request")
            if actor.kind != "person" or actor.delegation is not None:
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
            return Issued(_view(made.invitation), made.token)

        return await self._run(
            "invitations:create",
            f"role={_said(role)} {_where(scope)}",
            call,
            lambda made: f"invitation={made.invitation.id}",
        )

    async def revoke(self, id: str) -> InvitationView:
        async def call() -> InvitationView:
            binding = self._binding()
            found = await binding.store.get(_text(id))
            if found is None:
                raise InvitationError("invitation_unknown")
            try:
                await self._entitled(found.scope)
            except InvitationError as error:
                if error.code in {"not_entitled", "excluded"}:
                    raise _Masked(error.code) from None
                raise
            return _view(await binding.store.revoke(found.id, binding.clock()))

        return await self._run(
            "invitations:revoke",
            f"invitation={_said(id)}",
            call,
            lambda done: f"role={done.role} {_where(done.scope)}",
        )

    async def list(self, scope: Scope) -> tuple[InvitationView, ...]:
        async def call() -> tuple[InvitationView, ...]:
            target = _scope(scope)
            await self._entitled(target)
            return tuple(_view(i) for i in await self._binding().store.listed(target))

        return await self._run(
            "invitations:list", _where(scope), call, lambda found: f"count={len(found)}"
        )

    async def remove(self, person: str, scope: Scope) -> int:
        async def call() -> int:
            binding, target = self._binding(), _scope(scope)
            await self._entitled(target)
            return await binding.store.remove(_text(person), target, binding.clock())

        return await self._run(
            "identity:removed",
            f"person={_said(person)} {_where(scope)}",
            call,
            lambda count: f"removed={count}",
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
