from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from batten.contracts import INVITED_PERSON, LOCAL_PERSON, WORKSPACE_PERSON

from .entitlement_rows import APPLICATION

if TYPE_CHECKING:
    from umf_access.unified import AsyncSession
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


REFUSED = "umf identity refused: "
STARTUP_REFUSALS = {
    "not-signed": "the identity key is not one of the installation's",
    "expired": "the database refused the host's signed identity as expired; "
    "check that the host's clock agrees with the database's",
}


async def observe_head(
    session: AsyncSession, identity: Any, bundle: Any, reference: Any, signed: bool
) -> None:
    """Open the installation, and say in a plain sentence why a signed start was refused."""
    from umf_access.unified import SessionError, observe_table_head_async

    try:
        await observe_table_head_async(session, identity, bundle, reference)
    except SessionError as error:
        cause = error.__cause__
        said = getattr(getattr(cause, "diag", None), "message_primary", "") or ""
        reason = said.removeprefix(REFUSED) if said.startswith(REFUSED) else None
        if (
            not signed
            or getattr(cause, "sqlstate", None) != "28000"
            or reason not in STARTUP_REFUSALS
        ):
            raise
        raise ValueError(STARTUP_REFUSALS[reason]) from None


def shared_profile(configuration: Mapping[str, Any]) -> bool:
    return configuration.get("identityProfile") == SHARED


def check_shared(configuration: Mapping[str, Any]) -> None:
    if configuration.get("groupRoles"):
        raise ValueError(
            "a shared installation with group roles is not served: "
            "signed groups are not built (SD-035 3.9)"
        )


def fingerprint(key: bytes) -> str:
    return hashlib.sha256(FINGERPRINT_LABEL + key).hexdigest()


def encode(key_id: str, key: bytes) -> str:
    if not KEY_ID.fullmatch(key_id) or len(key) != 32:
        raise ValueError("malformed identity key")
    return key_id + "." + base64.urlsafe_b64encode(key).decode().rstrip("=")


def decode(value: str) -> tuple[str, bytes]:
    match = SECRET.fullmatch(value.strip())
    if match is None:
        raise ValueError("malformed identity key secret")
    return match["id"], base64.urlsafe_b64decode(match["key"] + "=")


def identity_signer(secret: str) -> tuple[IdentitySigner, str]:
    from umf_access.unified.signed_identity import IdentitySigner

    key_id, key = decode(secret)
    return IdentitySigner(key_id, key), fingerprint(key)


def permanent_id(subject: str, *, local: bool = False) -> bool:
    return PERSON.fullmatch(subject) is not None or (
        local and LOCAL.fullmatch(subject) is not None
    )


def person(
    subject: str, roles: Sequence[str], *, local: bool = False
) -> IdentityStatement:
    from umf_access.unified.signed_identity import IdentityStatement

    if not permanent_id(subject, local=local):
        raise ValueError("a signed person needs a permanent id")
    return IdentityStatement("person", subject, tuple(sorted(set(roles))))


def batch_identity() -> IdentityStatement:
    from umf_access.unified.signed_identity import IdentityStatement

    return IdentityStatement("batch", APPLICATION)


__all__ = [
    "SHARED",
    "observe_head",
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
