"""Client data, the relying party and the evidence a presence step leaves (CONTRACT-037)."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, replace
from typing import cast
from urllib.parse import urlsplit

from batten.contracts import Actor, AuditFacts, Observations, audit_facts, audited
from batten.presence._values import PresenceRefused
from webauthn.helpers import base64url_to_bytes

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class RelyingParty:
    """The WebAuthn relying party. `origin` is the one exact origin of the top-level page;
    `id` is its host. HTTPS is required off loopback."""

    id: str
    name: str
    origin: str

    def __post_init__(self) -> None:
        parts = urlsplit(self.origin)
        secure = parts.scheme == "https" or (
            parts.scheme == "http" and parts.hostname in LOOPBACK
        )
        if (
            not secure
            or parts.hostname != self.id
            or parts.path not in {"", "/"}
            or parts.query
            or parts.fragment
            or parts.username is not None
        ):
            raise ValueError(
                "relying party needs one exact origin whose host is its id"
            )


def credential_ref(credential_id: bytes) -> str:
    """The name of a credential in audit frames and notices."""
    return hashlib.sha256(credential_id).hexdigest()[:32]


def client_challenge(client_data_json: bytes) -> bytes:
    """The challenge of client data from a top-level page; anything framed is refused."""
    value = json.loads(client_data_json)
    if not isinstance(value, dict):
        raise ValueError("client data is not an object")
    data = cast(dict[str, object], value)
    if data.get("crossOrigin") not in {None, False} or "topOrigin" in data:
        raise PresenceRefused("cross_origin")
    return base64url_to_bytes(cast(str, data["challenge"]))


def admitted(credential: bytes, challenge: bytes, digest: str) -> None:
    """Name the credential, challenge and digest in the current call's audit facts."""
    facts = audit_facts()
    if facts is not None:
        facts.attributes = {
            **facts.attributes,
            "presence": True,
            "presence_credential": credential_ref(credential),
            "presence_challenge": hashlib.sha256(challenge).hexdigest()[:32],
            "presence_digest": digest,
        }


async def capture(
    observations: Observations,
    actor: Actor,
    name: str,
    status: str,
    code: str | None = None,
    credential: bytes | None = None,
) -> None:
    named = (
        {}
        if credential is None
        else {"presence_credential": credential_ref(credential)}
    )
    facts = replace(audit_facts() or AuditFacts(), code=code, attributes=named)
    with audited(facts):
        await observations.capture(actor, name, uuid.uuid4().hex, status, True)
