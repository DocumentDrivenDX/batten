"""Credentials, pending challenges and the challenge binding (CONTRACT-037 rule 3)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

DOMAIN = "batten.presence/1"
CHALLENGE_SECONDS = 120
GRANT_SECONDS = 300
MAX_PENDING = 8
MAX_PENDING_GRANTS = 4
MAX_CREDENTIALS = 10

PendingKind = Literal["assert", "register", "grant"]


class PresenceRefused(Exception):
    """A presence step was refused; `code` is for the audit record, never the caller."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def canonical(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8", errors="strict")


def inputs_digest(operation: str, inputs: object) -> str:
    """Hex SHA-256 of the canonical JSON of the operation id and its inputs."""
    return hashlib.sha256(
        canonical({"operation": operation, "inputs": inputs})
    ).hexdigest()


def challenge_binding(
    application: str, subject: str, operation: str, digest: str
) -> bytes:
    """The second half of a challenge: what the person's assertion is for."""
    text = "\n".join((DOMAIN, application, subject, operation, digest))
    return hashlib.sha256(text.encode("utf-8", errors="strict")).digest()


def hashed(value: str | bytes) -> bytes:
    raw = value.encode("utf-8", errors="strict") if isinstance(value, str) else value
    return hashlib.sha256(raw).digest()


@dataclass(frozen=True)
class Credential:
    """A passkey enrolled for one subject. `public_key` is the COSE key."""

    id: bytes
    subject: str
    public_key: bytes
    sign_count: int
    created_at: datetime
    transports: tuple[str, ...] = ()
    last_used_at: datetime | None = None
    suspect: bool = False
    removed_at: datetime | None = None

    @property
    def usable(self) -> bool:
        return not self.suspect and self.removed_at is None


@dataclass(frozen=True)
class Pending:
    """A challenge or grant waiting to be taken once. `key` is the assertion nonce, the
    registration challenge, or the SHA-256 of a grant; `session` and `grant` are hashes."""

    kind: PendingKind
    key: bytes
    subject: str
    created_at: datetime
    expires_at: datetime
    session: bytes = b""
    operation: str = ""
    digest: str = ""
    grant: bytes = b""
