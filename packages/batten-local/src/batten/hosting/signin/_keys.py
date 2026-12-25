from __future__ import annotations

import base64
import re
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

MIN_MODULUS_BITS = 2048
MIN_EXPONENT = 65537
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")


def _integer(value: object) -> int | None:
    if not isinstance(value, str) or not _BASE64URL.fullmatch(value):
        return None
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    return int.from_bytes(raw, "big")


def _usable(jwk: dict[str, Any]) -> rsa.RSAPublicKey | None:
    if (
        jwk.get("kty") != "RSA"
        or jwk.get("use", "sig") != "sig"
        or jwk.get("alg", "RS256") != "RS256"
    ):
        return None
    modulus, exponent = _integer(jwk.get("n")), _integer(jwk.get("e"))
    if (
        modulus is None
        or exponent is None
        or modulus.bit_length() < MIN_MODULUS_BITS
        or exponent < MIN_EXPONENT
        or exponent % 2 == 0
    ):
        return None
    try:
        return rsa.RSAPublicNumbers(exponent, modulus).public_key()
    except ValueError:
        return None


def key_set(document: object) -> dict[str, rsa.RSAPublicKey | None]:
    members = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(members, list):
        raise ValueError("no keys member")
    keys: dict[str, rsa.RSAPublicKey | None] = {}
    ambiguous: set[str] = set()
    for member in members:
        kid = member.get("kid") if isinstance(member, dict) else None
        if not isinstance(kid, str):
            continue
        if kid in keys:
            ambiguous.add(kid)
        keys[kid] = _usable(member)
    return {kid: None if kid in ambiguous else key for kid, key in keys.items()}
