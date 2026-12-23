"""A software WebAuthn authenticator for tests: ES256, `none` attestation."""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import cast

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url

UP, UV, AT = 0x01, 0x04, 0x40


class SoftAuthenticator:
    def __init__(self, rp_id: str, origin: str, *, verifies: bool = True) -> None:
        self.rp_id, self.origin, self.verifies = rp_id, origin, verifies
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id = secrets.token_bytes(16)
        self.count = 0

    @property
    def credential_id(self) -> str:
        return bytes_to_base64url(self.id)

    def _cose(self) -> bytes:
        numbers = self.key.public_key().public_numbers()
        return cbor2.dumps({
            1: 2,
            3: -7,
            -1: 1,
            -2: numbers.x.to_bytes(32, "big"),
            -3: numbers.y.to_bytes(32, "big"),
        })

    def _head(self, flags: int, rp_id: str | None) -> bytes:
        if self.verifies:
            flags |= UV
        return (
            hashlib.sha256((rp_id or self.rp_id).encode()).digest()
            + bytes([flags | UP])
            + self.count.to_bytes(4, "big")
        )

    def _client(
        self,
        kind: str,
        challenge: str,
        origin: str | None,
        extra: dict[str, object] | None = None,
    ) -> bytes:
        return json.dumps({
            "type": kind,
            "challenge": challenge,
            "origin": origin or self.origin,
            "crossOrigin": False,
            **(extra or {}),
        }).encode()

    def create(
        self,
        options: dict[str, object],
        *,
        origin: str | None = None,
        extra: dict[str, object] | None = None,
    ) -> dict[str, object]:
        client = self._client(
            "webauthn.create", cast(str, options["challenge"]), origin, extra
        )
        data = (
            self._head(AT, None)
            + bytes(16)
            + len(self.id).to_bytes(2, "big")
            + self.id
            + self._cose()
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})
        return {
            "id": self.credential_id,
            "rawId": self.credential_id,
            "type": "public-key",
            "response": {
                "clientDataJSON": bytes_to_base64url(client),
                "attestationObject": bytes_to_base64url(attestation),
                "transports": ["internal"],
            },
            "clientExtensionResults": {},
        }

    def get(
        self,
        options: dict[str, object],
        *,
        origin: str | None = None,
        rp_id: str | None = None,
        count: int | None = None,
        extra: dict[str, object] | None = None,
    ) -> dict[str, object]:
        self.count = self.count + 1 if count is None else count
        client = self._client(
            "webauthn.get", cast(str, options["challenge"]), origin, extra
        )
        data = self._head(0, rp_id)
        signature = self.key.sign(
            data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": self.credential_id,
            "rawId": self.credential_id,
            "type": "public-key",
            "response": {
                "clientDataJSON": bytes_to_base64url(client),
                "authenticatorData": bytes_to_base64url(data),
                "signature": bytes_to_base64url(signature),
            },
            "clientExtensionResults": {},
        }
