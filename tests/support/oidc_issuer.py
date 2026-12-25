from __future__ import annotations

import base64
import functools
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import pytest
from batten.hosting.signin import Answer, Issuer, Refused
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

ISSUER = "https://issuer.example/tenant-1/v2.0"
CLIENT = "client-1"
NOW = 1_800_000_000.0
KEYS_PATH = "/tenant-1/discovery/keys"
DISCOVERY_PATH = "/tenant-1/v2.0/.well-known/openid-configuration"


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


@functools.cache
def rsa_key(
    bits: int = 2048, slot: int = 0, exponent: int = 65537
) -> rsa.RSAPrivateKey:
    while True:
        base = rsa.generate_private_key(65537, bits)
        numbers = base.private_numbers()
        p, q = numbers.p, numbers.q
        phi = (p - 1) * (q - 1)
        if exponent == 65537 or math.gcd(exponent, phi) != 1:
            if exponent == 65537:
                return base
            continue
        d = pow(exponent, -1, phi)
        return rsa.RSAPrivateNumbers(
            p,
            q,
            d,
            rsa.rsa_crt_dmp1(d, p),
            rsa.rsa_crt_dmq1(d, q),
            rsa.rsa_crt_iqmp(p, q),
            rsa.RSAPublicNumbers(exponent, p * q),
        ).private_key()


@functools.cache
def ec_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _integer(value: int) -> str:
    return b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


@dataclass(frozen=True)
class SigningKey:
    kid: str
    private: rsa.RSAPrivateKey

    def jwk(self, **extra: Any) -> dict[str, Any]:
        numbers = self.private.public_key().public_numbers()
        return {
            "kty": "RSA",
            "kid": self.kid,
            "use": "sig",
            "alg": "RS256",
            "n": _integer(numbers.n),
            "e": _integer(numbers.e),
            **extra,
        }

    def pem(self) -> bytes:
        return self.private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )

    def sign(self, data: bytes) -> bytes:
        return self.private.sign(data, padding.PKCS1v15(), hashes.SHA256())


def dumps(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, separators=(",", ":")).encode("utf-8")


def forge(
    header: Mapping[str, Any],
    claims: Mapping[str, Any],
    sign: Callable[[bytes], bytes],
) -> str:
    signed = f"{b64(dumps(header))}.{b64(dumps(claims))}"
    return f"{signed}.{b64(sign(signed.encode('ascii')))}"


ABSENT = object()


def overlay(
    base: Mapping[str, Any], changes: Mapping[str, Any] | None
) -> dict[str, Any]:
    merged = {**base, **(changes or {})}
    return {k: v for k, v in merged.items() if v is not ABSENT}


class StubIssuer:
    def __init__(
        self,
        clock: Clock,
        issuer: str = ISSUER,
        client_id: str = CLIENT,
    ) -> None:
        self.clock, self.issuer, self.client_id = clock, issuer, client_id
        self.signing = SigningKey("key-1", rsa_key(2048, 0))
        self.published: Any = [self.signing.jwk()]
        self.cache_control: str | None = "max-age=3600"
        self.discovery_changes: dict[str, Any] = {}
        self.down = False
        self.status = 200
        self.requests: list[str] = []
        self.bodies: dict[str, bytes] = {}
        self.statuses: dict[str, int] = {}

    def fetched(self, path: str) -> int:
        return self.requests.count(path)

    def rotate(self, slot: int, *, publish: bool = True) -> SigningKey:
        self.signing = SigningKey(f"key-{slot + 1}", rsa_key(2048, slot))
        if publish:
            self.published.append(self.signing.jwk())
        return self.signing

    def claims(
        self, nonce: str = "nonce-1", changes: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        now = int(self.clock())
        return overlay(
            {
                "iss": self.issuer,
                "aud": self.client_id,
                "sub": "person-1",
                "iat": now,
                "exp": now + 300,
                "nonce": nonce,
                "email": "person@example.test",
                "email_verified": True,
            },
            changes,
        )

    def token(
        self,
        nonce: str = "nonce-1",
        *,
        claims: Mapping[str, Any] | None = None,
        header: Mapping[str, Any] | None = None,
        key: SigningKey | None = None,
    ) -> str:
        signer = key or self.signing
        head = overlay({"alg": "RS256", "typ": "JWT", "kid": signer.kid}, header)
        return forge(head, self.claims(nonce, claims), signer.sign)

    def discovery(self) -> dict[str, Any]:
        origin = "https://issuer.example"
        return overlay(
            {
                "issuer": self.issuer,
                "authorization_endpoint": f"{origin}/tenant-1/authorize",
                "token_endpoint": f"{origin}/tenant-1/token",
                "jwks_uri": f"{origin}{KEYS_PATH}",
                "end_session_endpoint": f"{origin}/tenant-1/logout",
                "id_token_signing_alg_values_supported": ["RS256"],
            },
            self.discovery_changes,
        )

    async def __call__(self, scope: Mapping[str, Any], receive: Any, send: Any) -> None:
        self.requests.append(scope["path"])
        status, headers, body = 200, [(b"content-type", b"application/json")], b""
        if scope["path"] in self.bodies:
            body = self.bodies[scope["path"]]
            status = self.statuses.get(scope["path"], 200)
        elif self.down:
            status = 503
        elif self.status != 200:
            status = self.status
        elif scope["path"] == "/tenant-1/v2.0/.well-known/openid-configuration":
            body = dumps(self.discovery())
        elif scope["path"] == KEYS_PATH:
            body = dumps({"keys": self.published})
            if self.cache_control is not None:
                headers.append((b"cache-control", self.cache_control.encode()))
        else:
            status = 404
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": headers,
        })
        await send({"type": "http.response.body", "body": body})

    async def transport(self, url: str) -> Answer:
        host, _, path = url.removeprefix("https://").partition("/")
        scope = {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "path": "/" + path,
            "headers": [(b"host", host.encode())],
        }
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        await self(scope, receive, send)
        start = sent[0]
        return Answer(
            start["status"],
            {k.decode().lower(): v.decode() for k, v in start["headers"]},
            b"".join(m.get("body", b"") for m in sent[1:]),
        )


async def refusal(issuer: Issuer, token: str, nonce: str = "nonce-1") -> str:
    with pytest.raises(Refused) as raised:
        await issuer.verify(token, nonce)
    return raised.value.reason
