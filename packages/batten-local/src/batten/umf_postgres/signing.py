"""Who a call on a shared table installation is for (SD-035 3.3). The host signs each
transaction with UMF's `umf.signed-identity/0.1` profile: a person as their permanent id with
the roles the gate gave them, batch work as the application. Groups are not signed: UMF's first
shared release refuses group rules, so no rule could read them (SD-035 3.9), and a shared
installation with group roles is refused until they are."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from batten.contracts import INVITED_PERSON, LOCAL_PERSON, WORKSPACE_PERSON

from .entitlement_rows import APPLICATION

if TYPE_CHECKING:
    from umf_access.unified.signed_identity import IdentitySigner, IdentityStatement

SHARED = "umf.signed-identity/0.1"
FINGERPRINT_LABEL = b"batten.identity-key-fingerprint/1\x00"
KEY_ID = re.compile(r"[a-z0-9_-]{1,32}")
SECRET = re.compile(r"(?P<id>[a-z0-9_-]{1,32})\.(?P<key>[A-Za-z0-9_-]{43})")
PERSON = re.compile(
    re.escape(WORKSPACE_PERSON)
    + r"[0-9]{1,20}|"
    + re.escape(INVITED_PERSON)
    + r"[0-9a-f]{32}"
)
LOCAL = re.compile(re.escape(LOCAL_PERSON) + r"[0-9a-f]{32}")
"""A development identity's permanent id, which only the local host signs (SD-035 3.8)."""


def shared_profile(configuration: Mapping[str, Any]) -> bool:
    return configuration.get("identityProfile") == SHARED


def check_shared(configuration: Mapping[str, Any]) -> None:
    """What a host refuses to serve on a shared installation: group roles, whose signed groups
    nothing here provides yet."""
    if configuration.get("groupRoles"):
        raise ValueError(
            "a shared installation with group roles is not served: "
            "signed groups are not built (SD-035 3.9)"
        )


def fingerprint(key: bytes) -> str:
    """SHA-256 of the key under a fixed label: shows that two places hold the same key."""
    return hashlib.sha256(FINGERPRINT_LABEL + key).hexdigest()


def encode(key_id: str, key: bytes) -> str:
    """The secret's text: the key id and the 32-byte key, base64url without padding."""
    if not KEY_ID.fullmatch(key_id) or len(key) != 32:
        raise ValueError("malformed identity key")
    return key_id + "." + base64.urlsafe_b64encode(key).decode().rstrip("=")


def decode(value: str) -> tuple[str, bytes]:
    """The key id and key the host signs with. The message never carries the value."""
    match = SECRET.fullmatch(value.strip())
    if match is None:
        raise ValueError("malformed identity key secret")
    return match["id"], base64.urlsafe_b64decode(match["key"] + "=")


def identity_signer(secret: str) -> tuple[IdentitySigner, str]:
    """The host's signer from its secret, and the fingerprint it logs at start."""
    from umf_access.unified.signed_identity import IdentitySigner

    key_id, key = decode(secret)
    return IdentitySigner(key_id, key), fingerprint(key)


def permanent_id(subject: str, *, local: bool = False) -> bool:
    """Whether a host may sign `subject` for a person: `local:` ids on the local host only."""
    return PERSON.fullmatch(subject) is not None or (
        local and LOCAL.fullmatch(subject) is not None
    )


def person(
    subject: str, roles: Sequence[str], *, local: bool = False
) -> IdentityStatement:
    """A person as the gate admitted them: their permanent id, never an email address."""
    from umf_access.unified.signed_identity import IdentityStatement

    if not permanent_id(subject, local=local):
        raise ValueError("a signed person needs a permanent id")
    return IdentityStatement("person", subject, tuple(sorted(set(roles))))


def batch_identity() -> IdentityStatement:
    """The application's batch identity, as the host signs it."""
    from umf_access.unified.signed_identity import IdentityStatement

    return IdentityStatement("batch", APPLICATION)


__all__ = [
    "SHARED",
    "batch_identity",
    "check_shared",
    "decode",
    "encode",
    "fingerprint",
    "identity_signer",
    "permanent_id",
    "person",
    "shared_profile",
]
