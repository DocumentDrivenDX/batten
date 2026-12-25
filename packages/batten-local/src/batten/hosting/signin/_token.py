from __future__ import annotations

import base64
import hmac
import json
import math
import re
from dataclasses import dataclass
from typing import Any, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ALGORITHM = "RS256"
MAX_TOKEN_BYTES = 16 * 1024
MAX_AGE_SECONDS = 600
SKEW_SECONDS = 60
FORBIDDEN_HEADERS = frozenset({"jku", "jwk", "x5u", "x5c", "crit"})
_BASE64URL = re.compile(r"[A-Za-z0-9_-]*")


class Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class IdToken:
    issuer: str
    subject: str
    issued: float
    expires: float
    email: str | None
    email_verified: bool


@dataclass(frozen=True)
class Parsed:
    kid: str
    claims: dict[str, Any]
    signed: bytes
    signature: bytes


def _decode(part: str) -> bytes:
    if not _BASE64URL.fullmatch(part) or len(part) % 4 == 1:
        raise Refused("token_malformed")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate member")
    return result


def _refuse_constant(name: str) -> Any:
    raise ValueError(name)


def _object(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_refuse_constant,
        )
    except (ValueError, RecursionError):
        raise Refused("token_malformed") from None
    if not isinstance(value, dict):
        raise Refused("token_malformed")
    return value


def _header(part: str) -> str:
    header = _object(_decode(part))
    if header.get("alg") != ALGORITHM or FORBIDDEN_HEADERS & header.keys():
        raise Refused("token_alg")
    kid = header.get("kid")
    if not isinstance(kid, str) or not 0 < len(kid) <= 256:
        raise Refused("token_malformed")
    return kid


def parse(token: str) -> Parsed:
    if len(token) > MAX_TOKEN_BYTES or not token.isascii():
        raise Refused("token_malformed")
    parts = token.split(".")
    if len(parts) != 3:
        raise Refused("token_malformed")
    kid = _header(parts[0])
    claims = _object(_decode(parts[1]))
    signature = _decode(parts[2])
    return Parsed(kid, claims, f"{parts[0]}.{parts[1]}".encode("ascii"), signature)


def _number(claims: dict[str, Any], name: str) -> float:
    value = claims.get(name)
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise Refused("token_claims")
    return float(value)


def _audience(claims: dict[str, Any], client_id: str) -> None:
    audience = claims.get("aud")
    if isinstance(audience, list):
        trusted = bool(audience) and all(
            a == client_id for a in cast(list[Any], audience)
        )
    else:
        trusted = audience == client_id
    if not trusted or claims.get("azp", client_id) != client_id:
        raise Refused("token_audience")


def _times(claims: dict[str, Any], now: float, skew: float) -> tuple[float, float]:
    expires, issued = _number(claims, "exp"), _number(claims, "iat")
    if now > expires + skew or now - issued > MAX_AGE_SECONDS:
        raise Refused("token_expired")
    if issued > now + skew:
        raise Refused("token_not_yet")
    if "nbf" in claims and _number(claims, "nbf") > now + skew:
        raise Refused("token_not_yet")
    return issued, expires


def _nonce(claims: dict[str, Any], expected: str) -> None:
    nonce = claims.get("nonce")
    if not isinstance(nonce, str) or not hmac.compare_digest(
        nonce.encode("utf-8"), expected.encode("utf-8")
    ):
        raise Refused("token_nonce")


def _subject(claims: dict[str, Any]) -> str:
    subject = claims.get("sub")
    if not isinstance(subject, str) or not 0 < len(subject) <= 255:
        raise Refused("token_subject")
    if not subject.isprintable():
        raise Refused("token_subject")
    return subject


def _signed(parsed: Parsed, key: rsa.RSAPublicKey) -> None:
    try:
        key.verify(parsed.signature, parsed.signed, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise Refused("token_signature") from None


def check(
    parsed: Parsed,
    key: rsa.RSAPublicKey,
    *,
    issuer: str,
    client_id: str,
    nonce: str,
    now: float,
    skew: float = SKEW_SECONDS,
) -> IdToken:
    _signed(parsed, key)
    claims = parsed.claims
    if claims.get("iss") != issuer:
        raise Refused("token_issuer")
    _audience(claims, client_id)
    issued, expires = _times(claims, now, skew)
    _nonce(claims, nonce)
    subject = _subject(claims)
    email = claims.get("email")
    return IdToken(
        issuer=issuer,
        subject=subject,
        issued=issued,
        expires=expires,
        email=email if isinstance(email, str) else None,
        email_verified=claims.get("email_verified") is True,
    )
