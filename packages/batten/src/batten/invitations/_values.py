from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from batten.contracts import INVITED_PERSON

ID_BYTES = 16
SECRET_BYTES = 32
MAX_FIELD_BYTES = 512
_TOKEN = re.compile(r"^([0-9a-f]{32})\.([A-Za-z0-9_-]{43})$")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class InvitationError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Scope:
    """One resource of a kind the release declares (CONTRACT-035)."""

    kind: str
    id: str


@dataclass(frozen=True)
class Person:
    subject: str
    user_id: str
    email: str


@dataclass(frozen=True)
class RoleRule:
    inviters: frozenset[str]
    scope_kinds: frozenset[str]
    shareable: bool = False
    fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rules:
    roles: Mapping[str, RoleRule]
    max_lifetime: timedelta
    max_uses: int

    def __post_init__(self) -> None:
        if self.max_lifetime <= timedelta(0) or self.max_uses < 1:
            raise ValueError("invitation ceilings must be positive")
        for rule in self.roles.values():
            if not rule.inviters or not rule.scope_kinds:
                raise ValueError("an invitable role names its inviters and scope kinds")
            if len(set(rule.fields)) != len(rule.fields) or not all(
                _NAME.match(f) for f in rule.fields
            ):
                raise ValueError("join fields are distinct lowercase names")


@dataclass(frozen=True)
class Request:
    role: str
    scope: Scope
    lifetime: timedelta
    email: str | None = None
    uses: int = 1


@dataclass(frozen=True)
class Invitation:
    id: str
    secret_hash: str
    inviter: Person
    role: str
    scope: Scope
    fields: tuple[str, ...]
    email: str | None
    limit: int
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None

    @property
    def multiple(self) -> bool:
        return self.email is None


@dataclass(frozen=True)
class Created:
    invitation: Invitation
    token: str


@dataclass(frozen=True)
class Admission:
    invitation_id: str
    person_id: str
    subject: str
    user_id: str
    role: str
    scope: Scope
    joined_at: datetime
    fields: Mapping[str, str] = field(default_factory=dict)
    removed_at: datetime | None = None


@dataclass(frozen=True)
class Joined:
    admission: Admission
    new: bool


@dataclass(frozen=True)
class Join:
    token: str
    person: Person
    at: datetime
    fields: Mapping[str, str] = field(default_factory=dict)
    on_roster: bool = False
    recorded: Callable[[Joined], Awaitable[None]] | None = None


def mint_person_id() -> str:
    return INVITED_PERSON + secrets.token_hex(ID_BYTES)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def parse_token(token: str) -> tuple[str, str]:
    found = _TOKEN.match(token)
    if found is None:
        raise InvitationError("invitation_unknown")
    return found.group(1), found.group(2)


def secret_matches(invitation: Invitation, secret: str) -> bool:
    return hmac.compare_digest(invitation.secret_hash, hash_secret(secret))


_ASCII_UPPER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}
MAX_ADDRESS = 254


def _address(email: str) -> str | None:
    """The form in which two addresses are compared (SD-039 3.6); `None` is no address.

    An address with a control character, or longer than 254 characters, is no address: it matches
    nothing. An address of ASCII characters only is compared after folding A to Z. An address with
    any character outside ASCII is not folded: it matches only the identical code points. Nothing
    is normalised: no Unicode normalisation, no IDNA conversion, no handling of dots or `+` tags.
    An address with a character outside ASCII must never be used to look a person up for a merge.
    """
    if len(email) > MAX_ADDRESS or not email.isprintable():
        return None
    if email.isascii():
        return email.translate(_ASCII_UPPER)
    return email


def same_address(invited: str, given: str) -> bool:
    folded = _address(invited)
    return folded is not None and folded == _address(given)


def _aware(at: datetime) -> datetime:
    if at.tzinfo is None:
        raise ValueError("times are timezone-aware")
    return at


def _check_uses(rules: Rules, rule: RoleRule, request: Request) -> None:
    if request.email is None:
        if not rule.shareable:
            raise InvitationError("not_shareable")
        if not 1 <= request.uses <= rules.max_uses:
            raise InvitationError("uses_not_allowed")
        return
    if request.uses != 1:
        raise InvitationError("uses_not_allowed")
    local, at, domain = request.email.partition("@")
    if not (local and at and domain) or _address(request.email) is None:
        raise InvitationError("malformed")


def plan(
    rules: Rules,
    inviter: Person,
    inviter_roles: frozenset[str],
    request: Request,
    now: datetime,
) -> Created:
    """A new invitation for `request`, or the refusal. The inviter's entitlement to the scope is
    the host's to check (CONTRACT-035, action `invite`)."""
    rule = rules.roles.get(request.role)
    if rule is None:
        raise InvitationError("not_invitable")
    if not rule.inviters & inviter_roles:
        raise InvitationError("not_inviter")
    if request.scope.kind not in rule.scope_kinds or not request.scope.id:
        raise InvitationError("scope_not_allowed")
    if request.lifetime <= timedelta(0) or request.lifetime > rules.max_lifetime:
        raise InvitationError("lifetime_not_allowed")
    _check_uses(rules, rule, request)
    secret = secrets.token_urlsafe(SECRET_BYTES)
    invitation = Invitation(
        id=secrets.token_hex(ID_BYTES),
        secret_hash=hash_secret(secret),
        inviter=inviter,
        role=request.role,
        scope=request.scope,
        fields=rule.fields,
        email=request.email,
        limit=request.uses,
        created_at=_aware(now),
        expires_at=now + request.lifetime,
    )
    return Created(invitation, f"{invitation.id}.{secret}")


def _given(invitation: Invitation, given: Mapping[str, str]) -> dict[str, str]:
    if set(given) != set(invitation.fields):
        raise InvitationError("fields_invalid")
    for value in given.values():
        if (
            not value
            or len(value.encode()) > MAX_FIELD_BYTES
            or not value.isprintable()
        ):
            raise InvitationError("fields_invalid")
    return dict(given)


def decide(
    join: Join,
    invitation: Invitation | None,
    secret: str,
    known: tuple[Admission, ...],
    uses: int,
) -> Joined:
    if invitation is None or not secret_matches(invitation, secret):
        raise InvitationError("invitation_unknown")
    person = join.person
    if join.on_roster:
        raise InvitationError("on_roster")
    if any(a.subject == person.subject and a.user_id != person.user_id for a in known):
        raise InvitationError("mismatch")
    theirs = [a for a in known if a.user_id == person.user_id]
    mine = [a for a in theirs if a.invitation_id == invitation.id]
    live = [a for a in mine if a.removed_at is None]
    if live:
        return Joined(live[0], new=False)
    if mine:
        raise InvitationError("removed")
    now = _aware(join.at)
    if invitation.revoked_at is not None:
        raise InvitationError("invitation_revoked")
    if now >= invitation.expires_at:
        raise InvitationError("invitation_expired")
    if invitation.email is not None and not same_address(
        invitation.email, person.email
    ):
        raise InvitationError("email_mismatch")
    if uses >= invitation.limit:
        raise InvitationError("invitation_used")
    fields = _given(invitation, join.fields)
    return Joined(
        Admission(
            invitation_id=invitation.id,
            person_id=theirs[0].person_id if theirs else mint_person_id(),
            subject=person.subject,
            user_id=person.user_id,
            role=invitation.role,
            scope=invitation.scope,
            joined_at=now,
            fields=fields,
        ),
        new=True,
    )
