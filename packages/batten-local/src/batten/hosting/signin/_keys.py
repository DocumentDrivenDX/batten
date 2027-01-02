from __future__ import annotations

from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa

from ._wire import decode

MIN_MODULUS_BITS = 2048
MAX_MODULUS_BITS = 8192
MIN_EXPONENT = 65537
MAX_EXPONENT = 2**32


def _integer(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        return int.from_bytes(decode(value), "big")
    except ValueError:
        return None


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
        or not MIN_MODULUS_BITS <= modulus.bit_length() <= MAX_MODULUS_BITS
        or not MIN_EXPONENT <= exponent <= MAX_EXPONENT
    ):
        return None
    try:
        return rsa.RSAPublicNumbers(exponent, modulus).public_key()
    except ValueError:
        return None


def key_set(document: object) -> dict[str, rsa.RSAPublicKey]:
    members = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(members, list):
        raise ValueError("no keys member")
    named = [
        m for m in members if isinstance(m, dict) and isinstance(m.get("kid"), str)
    ]
    kids = [m["kid"] for m in named]
    if len(set(kids)) != len(kids):
        raise ValueError("two keys of one kid")
    usable = ((m["kid"], _usable(m)) for m in named)
    return {kid: key for kid, key in usable if key is not None}
