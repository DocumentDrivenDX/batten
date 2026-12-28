from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol

from batten.secrets import Secrets

_HANDLE = re.compile(r"[A-Za-z0-9_-]{43}")
EndReason = Literal[
    "sign_out",
    "replaced",
    "evicted",
    "expired",
    "person_end",
    "issuer_removed",
    "renewal_failed",
]
Outcome = Literal["success", "retryable", "uncertain", "definitive"]


def handle_hash(handle: str) -> str | None:
    if not _HANDLE.fullmatch(handle):
        return None
    return digest(handle)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class CredentialError(Exception):
    def __init__(self) -> None:
        super().__init__("renewal credential unavailable")


@dataclass(frozen=True)
class SealedCredential:
    version: str
    ciphertext: bytes = field(repr=False)


class RenewalKeys:
    """An externally provisioned AES-256-GCM keyring with one write version."""

    def __init__(self, active: str, keys: Mapping[str, bytes]) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if active not in keys or any(
            not version or len(key) != 32 for version, key in keys.items()
        ):
            raise CredentialError
        self._active = active
        self._keys = {version: AESGCM(key) for version, key in keys.items()}

    @classmethod
    async def from_secrets(
        cls, source: Secrets, active: str, purposes: Mapping[str, str]
    ) -> RenewalKeys:
        keys = {}
        for version, purpose in purposes.items():
            secret = await source.resolve(purpose)
            try:
                keys[version] = base64.b64decode(secret.reveal(), validate=True)
            except ValueError:
                raise CredentialError from None
        return cls(active, keys)

    @staticmethod
    def _aad(application: str, session_hash: str, issuer: str, version: str) -> bytes:
        return json.dumps(
            [application, session_hash, issuer, version], separators=(",", ":")
        ).encode()

    def seal(
        self, application: str, session_hash: str, issuer: str, credential: str
    ) -> SealedCredential:
        if not credential:
            raise CredentialError
        nonce = secrets.token_bytes(12)
        aad = self._aad(application, session_hash, issuer, self._active)
        ciphertext = self._keys[self._active].encrypt(nonce, credential.encode(), aad)
        return SealedCredential(self._active, nonce + ciphertext)

    def open(
        self, application: str, session_hash: str, issuer: str, sealed: SealedCredential
    ) -> str:
        from cryptography.exceptions import InvalidTag

        try:
            aad = self._aad(application, session_hash, issuer, sealed.version)
            return (
                self
                ._keys[sealed.version]
                .decrypt(sealed.ciphertext[:12], sealed.ciphertext[12:], aad)
                .decode()
            )
        except (KeyError, InvalidTag, ValueError):
            raise CredentialError from None


@dataclass(frozen=True)
class Attempt:
    issuer: str
    nonce: str = field(repr=False)
    verifier: str = field(repr=False)
    return_path: str
    expires_at: datetime


@dataclass(frozen=True)
class NewSession:
    issuer: str
    subject: str
    email: str | None = None
    email_verified: bool = False
    groups: tuple[str, ...] = ()
    idle: timedelta = timedelta(hours=12)
    maximum: timedelta = timedelta(days=7)
    renewal: str | None = field(default=None, repr=False)
    initial_nonce: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not timedelta(0) < self.idle <= timedelta(hours=24) or not timedelta(
            0
        ) < self.maximum <= timedelta(days=30):
            raise ValueError("invalid session bounds")
        if (self.renewal is None) != (self.initial_nonce is None):
            raise ValueError("renewal requires an initial nonce")


@dataclass(frozen=True)
class Session:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool
    groups: tuple[str, ...]
    created_at: datetime
    last_seen: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    allowed_roles: tuple[str, ...]
    roles: tuple[str, ...]


@dataclass(frozen=True)
class RenewalStatus:
    generation: int
    state: str


@dataclass(frozen=True)
class RenewalClaim:
    generation: int
    owner: str = field(repr=False)
    issuer: str
    subject: str
    credential: str = field(repr=False)
    initial_nonce_hash: str = field(repr=False)


@dataclass(frozen=True)
class Revocation:
    issuer: str
    credential: str = field(repr=False)


@dataclass(frozen=True)
class RenewalRecord:
    sealed: SealedCredential | None = field(default=None, repr=False)
    initial_nonce_hash: str | None = field(default=None, repr=False)
    generation: int = 0
    state: str = "ready"
    owner: str | None = field(default=None, repr=False)
    lease_until: datetime | None = None

    def expire_claim(self, now: datetime) -> RenewalRecord:
        if (
            self.state == "claimed"
            and self.lease_until is not None
            and self.lease_until <= now
        ):
            return replace(self, state="uncertain", owner=None, lease_until=None)
        return self

    def clear(self) -> RenewalRecord:
        return RenewalRecord(generation=self.generation, state="ended")

    def status(self) -> RenewalStatus:
        return RenewalStatus(
            self.generation, self.state if self.sealed is not None else "absent"
        )


@dataclass(frozen=True)
class StoredSession:
    session: Session
    idle: timedelta
    renewal: RenewalRecord
    ended_at: datetime | None = None
    ended_reason: EndReason | None = None

    def end(self, now: datetime, reason: EndReason) -> StoredSession:
        if self.ended_at is not None:
            return self
        return replace(
            self, ended_at=now, ended_reason=reason, renewal=self.renewal.clear()
        )

    def expired(self, now: datetime) -> bool:
        return (
            min(self.session.idle_expires_at, self.session.absolute_expires_at) <= now
        )


def new_record(
    application: str,
    hashed: str,
    value: NewSession,
    now: datetime,
    keys: RenewalKeys | None,
) -> StoredSession:
    renewal = RenewalRecord()
    if value.renewal is not None:
        if keys is None or value.initial_nonce is None:
            raise CredentialError
        renewal = RenewalRecord(
            keys.seal(application, hashed, value.issuer, value.renewal),
            digest(value.initial_nonce),
        )
    session = Session(
        value.issuer,
        value.subject,
        value.email,
        value.email_verified,
        value.groups,
        now,
        now,
        now + value.idle,
        now + value.maximum,
        (),
        (),
    )
    return StoredSession(session, value.idle, renewal)


def claim_record(
    application: str,
    hashed: str,
    row: StoredSession,
    generation: int,
    now: datetime,
    lease: timedelta,
    keys: RenewalKeys | None,
) -> tuple[StoredSession, RenewalClaim | RenewalStatus]:
    record = row.renewal.expire_claim(now)
    row = replace(row, renewal=record)
    if (
        record.generation != generation
        or record.state != "ready"
        or record.sealed is None
    ):
        return row, record.status()
    try:
        if keys is None or record.initial_nonce_hash is None:
            raise CredentialError
        credential = keys.open(application, hashed, row.session.issuer, record.sealed)
    except CredentialError:
        return row.end(now, "renewal_failed"), RenewalStatus(
            generation, "renewal_failed"
        )
    owner = secrets.token_urlsafe(32)
    claimed = replace(record, state="claimed", owner=owner, lease_until=now + lease)
    return replace(row, renewal=claimed), RenewalClaim(
        generation,
        owner,
        row.session.issuer,
        row.session.subject,
        credential,
        record.initial_nonce_hash,
    )


def complete_record(
    application: str,
    hashed: str,
    row: StoredSession,
    claim: RenewalClaim,
    outcome: Outcome,
    replacement: str | None,
    now: datetime,
    keys: RenewalKeys | None,
) -> tuple[StoredSession, bool]:
    record = row.renewal.expire_claim(now)
    row = replace(row, renewal=record)
    if (
        record.generation != claim.generation
        or record.owner != claim.owner
        or record.state != "claimed"
    ):
        return row, False
    if outcome == "definitive":
        return row.end(now, "renewal_failed"), True
    if outcome == "success":
        try:
            if keys is None or record.sealed is None:
                raise CredentialError
            credential = (
                replacement
                if replacement is not None
                else keys.open(application, hashed, row.session.issuer, record.sealed)
            )
            sealed = keys.seal(application, hashed, row.session.issuer, credential)
        except CredentialError:
            return row.end(now, "renewal_failed"), False
        next_record = RenewalRecord(
            sealed, record.initial_nonce_hash, record.generation + 1
        )
    else:
        next_record = replace(
            record,
            state="ready" if outcome == "retryable" else "uncertain",
            owner=None,
            lease_until=None,
        )
    return replace(row, renewal=next_record), True


def revocation(
    application: str, hashed: str, row: StoredSession, keys: RenewalKeys | None
) -> Revocation | None:
    if row.renewal.sealed is None or keys is None:
        return None
    try:
        return Revocation(
            row.session.issuer,
            keys.open(application, hashed, row.session.issuer, row.renewal.sealed),
        )
    except CredentialError:
        return None


class RenewalStore(Protocol):
    """Claims commit before issuer dispatch. Only a confirmed unconsumed credential
    may complete as retryable. An unknown dispatch outcome completes as uncertain.
    A waiter observes status or an advanced generation without dispatching.
    """

    async def renewal_status(self, handle: str) -> RenewalStatus: ...
    async def claim(
        self, handle: str, generation: int
    ) -> RenewalClaim | RenewalStatus: ...
    async def complete(
        self,
        handle: str,
        claim: RenewalClaim,
        outcome: Outcome,
        replacement: str | None = None,
    ) -> bool: ...


class SignInStore(RenewalStore, Protocol):
    async def register_issuer(
        self, issuer: str, client_id: str, roles: tuple[str, ...]
    ) -> None: ...
    async def create_attempt(
        self, state: str, issuer: str, nonce: str, verifier: str, return_path: str
    ) -> bool: ...
    async def consume_attempt(self, state: str, issuer: str) -> Attempt | None: ...
    async def create_session(
        self, handle: str, value: NewSession, previous: str | None = None
    ) -> bool: ...
    async def identify(self, handle: str) -> Session | str: ...
    async def end_session(self, handle: str) -> Revocation | None: ...
    async def end_person(self, issuer: str, subject: str) -> tuple[Revocation, ...]: ...
    async def cleanup(self) -> None: ...
    async def configure_roles(
        self,
        issuer: str,
        allowed: tuple[str, ...],
        groups: Mapping[str, tuple[str, ...]],
        roster: Mapping[str, tuple[str, ...]],
    ) -> None: ...
    async def remove_issuer(self, issuer: str) -> tuple[Revocation, ...]: ...
    async def sweep(self) -> None: ...
