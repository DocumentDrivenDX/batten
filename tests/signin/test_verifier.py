from __future__ import annotations

import hashlib
import hmac
from typing import Any

import pytest
from batten.hosting.signin import Issuer
from support.oidc_issuer import (
    ABSENT,
    CLIENT,
    ISSUER,
    SigningKey,
    StubIssuer,
    b64,
    dumps,
    ec_key,
    forge,
    refusal,
    rsa_key,
    unb64,
)


async def test_a_good_token_is_accepted(stub: StubIssuer, issuer: Issuer) -> None:
    token = await issuer.verify(stub.token(), "nonce-1")
    assert (token.issuer, token.subject) == (ISSUER, "person-1")
    assert token.email == "person@example.test"
    assert token.email_verified is True
    assert token.expires == int(stub.clock()) + 300


async def test_email_is_verified_only_when_the_claim_is_true(
    stub: StubIssuer, issuer: Issuer
) -> None:
    for value in ("true", 1, None, ABSENT):
        token = await issuer.verify(
            stub.token(claims={"email_verified": value}), "nonce-1"
        )
        assert token.email_verified is False


def tamper_payload(token: str) -> str:
    head, payload, signature = token.split(".")
    raw = unb64(payload).replace(b"person-1", b"person-2")
    return f"{head}.{b64(raw)}.{signature}"


def tamper_signature(token: str) -> str:
    head, payload, signature = token.split(".")
    raw = bytearray(unb64(signature))
    raw[-1] ^= 1
    return f"{head}.{payload}.{b64(bytes(raw))}"


@pytest.mark.parametrize("tamper", [tamper_payload, tamper_signature])
async def test_a_changed_byte_is_refused(
    stub: StubIssuer, issuer: Issuer, tamper: Any
) -> None:
    assert await refusal(issuer, tamper(stub.token())) == "token_signature"


async def test_a_token_signed_by_another_key_is_refused(
    stub: StubIssuer, issuer: Issuer
) -> None:
    attacker = SigningKey("key-1", rsa_key(2048, 7))
    assert await refusal(issuer, stub.token(key=attacker)) == "token_signature"


def hs256(secret: bytes) -> Any:
    return lambda data: hmac.new(secret, data, hashlib.sha256).digest()


async def test_algorithm_confusion_is_refused(stub: StubIssuer, issuer: Issuer) -> None:
    claims = stub.claims()
    head: dict[str, Any] = {"typ": "JWT", "kid": "key-1"}
    jwk = dumps(stub.published[0])
    forged = {
        "none": forge({**head, "alg": "none"}, claims, lambda data: b""),
        "none, signed": forge({**head, "alg": "none"}, claims, stub.signing.sign),
        "HS256 keyed with the PEM": forge(
            {**head, "alg": "HS256"}, claims, hs256(stub.signing.pem())
        ),
        "HS256 keyed with the JWK": forge({**head, "alg": "HS256"}, claims, hs256(jwk)),
        "HS256 keyed with the modulus": forge(
            {**head, "alg": "HS256"},
            claims,
            hs256(unb64(stub.published[0]["n"])),
        ),
        "RS384": forge({**head, "alg": "RS384"}, claims, stub.signing.sign),
        "lower case": forge({**head, "alg": "rs256"}, claims, stub.signing.sign),
        "no alg": forge(head, claims, stub.signing.sign),
        "alg a list": forge({**head, "alg": ["RS256"]}, claims, stub.signing.sign),
    }
    for name, token in forged.items():
        assert await refusal(issuer, token) == "token_alg", name


@pytest.mark.parametrize(
    "extra",
    [
        {"jwk": {"kty": "RSA", "n": "AQAB", "e": "AQAB"}},
        {"jku": "https://attacker.example/keys"},
        {"x5u": "https://attacker.example/chain"},
        {"x5c": ["AAAA"]},
        {"crit": ["exp"]},
    ],
)
async def test_a_key_in_the_header_is_refused(
    stub: StubIssuer, cold: Issuer, extra: dict[str, Any]
) -> None:
    assert await refusal(cold, stub.token(header=extra)) == "token_alg"
    assert stub.requests == []


async def test_rs256_over_another_key_type_is_refused(
    stub: StubIssuer, cold: Issuer
) -> None:
    issuer = cold
    public = ec_key().public_key().public_numbers()
    stub.published.append({
        "kty": "EC",
        "kid": "ec-1",
        "crv": "P-256",
        "x": b64(public.x.to_bytes(32, "big")),
        "y": b64(public.y.to_bytes(32, "big")),
    })
    await issuer.tick()
    token = forge(
        {"alg": "RS256", "kid": "ec-1"}, stub.claims(), lambda data: b"\x00" * 64
    )
    assert await refusal(issuer, token) == "token_signature"


async def test_a_key_that_is_not_for_signing_or_not_rs256_is_refused(
    stub: StubIssuer, issuer: Issuer
) -> None:
    other = SigningKey("odd", rsa_key(2048, 3))
    for extra in (
        {"use": "enc"},
        {"alg": "RS384"},
        {"alg": "RS512"},
        {"kty": "oct"},
        {"e": b64(bytes([3]))},
        {"e": b64(bytes([1, 0, 0]))},
    ):
        stub.published[:] = [other.jwk(**extra)]
        issuer = Issuer(ISSUER, CLIENT, stub.transport, stub.clock)
        await issuer.tick()
        assert await refusal(issuer, stub.token(key=other)) == "token_signature"


async def test_a_short_key_is_refused(stub: StubIssuer, cold: Issuer) -> None:
    short = SigningKey("key-1", rsa_key(1024))
    stub.published[:] = [short.jwk()]
    await cold.tick()
    assert await refusal(cold, stub.token(key=short)) == "token_signature"


async def test_a_duplicated_key_id_is_refused(stub: StubIssuer, cold: Issuer) -> None:
    stub.published.append(SigningKey("key-1", rsa_key(2048, 9)).jwk())
    await cold.tick()
    assert await refusal(cold, stub.token()) == "token_signature"


@pytest.mark.parametrize(
    ("changes", "reason", "accepted"),
    [
        ({"exp": -61}, "token_expired", False),
        ({"exp": -59}, "token_expired", True),
        ({"nbf": 61}, "token_not_yet", False),
        ({"nbf": 59}, "token_not_yet", True),
        ({"iat": 61}, "token_not_yet", False),
        ({"iat": -11 * 60, "exp": 300}, "token_expired", False),
        ({"iat": -9 * 60, "exp": 300}, "token_expired", True),
    ],
)
async def test_times(
    stub: StubIssuer,
    issuer: Issuer,
    changes: dict[str, int],
    reason: str,
    accepted: bool,
) -> None:
    now = int(stub.clock())
    claims = {k: now + v for k, v in changes.items()}
    token = stub.token(claims=claims)
    if accepted:
        await issuer.verify(token, "nonce-1")
    else:
        assert await refusal(issuer, token) == reason


@pytest.mark.parametrize("name", ["exp", "iat"])
@pytest.mark.parametrize("value", [ABSENT, "soon", True, None, [1]])
async def test_required_times_that_are_not_numbers_are_refused(
    stub: StubIssuer, issuer: Issuer, name: str, value: Any
) -> None:
    token = stub.token(claims={name: value})
    assert await refusal(issuer, token) == "token_claims"


async def test_a_not_before_that_is_not_a_number_is_refused(
    stub: StubIssuer, issuer: Issuer
) -> None:
    assert await refusal(issuer, stub.token(claims={"nbf": "x"})) == "token_claims"


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "client-2"},
        {"aud": ["client-2", "client-3"]},
        {"aud": [CLIENT, "client-2"], "azp": "client-2"},
        {"aud": [CLIENT, "client-2"]},
        {"aud": [CLIENT, "client-2"], "azp": CLIENT},
        {"aud": ["client-2", CLIENT], "azp": CLIENT},
        {"aud": [], "azp": CLIENT},
        {"aud": ABSENT},
        {"aud": [CLIENT, 7], "azp": CLIENT},
        {"aud": 7},
        {"aud": CLIENT + "x"},
    ],
)
async def test_the_audience_is_the_client(
    stub: StubIssuer, issuer: Issuer, claims: dict[str, Any]
) -> None:
    assert await refusal(issuer, stub.token(claims=claims)) == "token_audience"


async def test_a_list_audience_of_only_the_client_with_azp_is_accepted(
    stub: StubIssuer, issuer: Issuer
) -> None:
    claims = {"aud": [CLIENT], "azp": CLIENT}
    await issuer.verify(stub.token(claims=claims), "nonce-1")


@pytest.mark.parametrize(
    "iss",
    [ISSUER + "/", ISSUER.upper(), ISSUER + " ", "https://issuer.example", ABSENT, 7],
)
async def test_the_issuer_must_equal_the_registered_one(
    stub: StubIssuer, issuer: Issuer, iss: Any
) -> None:
    assert await refusal(issuer, stub.token(claims={"iss": iss})) == "token_issuer"


async def test_the_nonce_must_be_the_attempts(stub: StubIssuer, issuer: Issuer) -> None:
    assert await refusal(issuer, stub.token("nonce-2")) == "token_nonce"
    assert await refusal(issuer, stub.token(claims={"nonce": ABSENT})) == "token_nonce"
    assert await refusal(issuer, stub.token(claims={"nonce": 1})) == "token_nonce"
    assert await refusal(issuer, stub.token(claims={"nonce": ""})) == "token_nonce"


async def test_an_empty_expected_nonce_is_a_programming_error(
    stub: StubIssuer, issuer: Issuer
) -> None:
    with pytest.raises(ValueError):
        await issuer.verify(stub.token(claims={"nonce": ""}), "")


@pytest.mark.parametrize("sub", ["", "x" * 256, "a\nb", "a\x00b", 7, None, ABSENT])
async def test_the_subject_is_one_to_255_printable_characters(
    stub: StubIssuer, issuer: Issuer, sub: Any
) -> None:
    assert await refusal(issuer, stub.token(claims={"sub": sub})) == "token_subject"


async def test_the_longest_subject_is_accepted(
    stub: StubIssuer, issuer: Issuer
) -> None:
    token = await issuer.verify(stub.token(claims={"sub": "x" * 255}), "nonce-1")
    assert len(token.subject) == 255


async def test_malformed_tokens_are_refused_before_any_fetch(
    stub: StubIssuer, cold: Issuer
) -> None:
    issuer = cold
    good = stub.token()
    head, payload, signature = good.split(".")
    cases = {
        "two parts": f"{head}.{payload}",
        "four parts": good + ".AAAA",
        "empty": "",
        "not base64url": f"{head}.{payload}.!!!!",
        "padding": f"{head}.{payload}.AA==",
        "one character too many": f"{head}.{payload}.A",
        "not json": f"{b64(b'{')}.{payload}.{signature}",
        "header not an object": f"{b64(b'[]')}.{payload}.{signature}",
        "payload not an object": f"{head}.{b64(b'7')}.{signature}",
        "not utf-8": head + "." + b64(bytes([255])) + "." + signature,
        "not ascii": good + "é",
        "too long": good + "A" * 16 * 1024,
    }
    for name, token in cases.items():
        assert await refusal(issuer, token) == "token_malformed", name
    assert stub.requests == []


async def test_duplicate_members_and_bad_numbers_are_refused(
    stub: StubIssuer, issuer: Issuer
) -> None:
    signing = stub.signing
    claims = dumps(stub.claims())
    for header in (
        b'{"alg":"none","alg":"RS256","kid":"key-1"}',
        b'{"alg":"RS256","kid":"key-1","kid":"key-1"}',
    ):
        signed = f"{b64(header)}.{b64(claims)}"
        token = f"{signed}.{b64(signing.sign(signed.encode()))}"
        assert await refusal(issuer, token) == "token_malformed"
    nan = claims[:-1] + b',"exp":NaN}'
    signed = f"{b64(dumps({'alg': 'RS256', 'kid': 'key-1'}))}.{b64(nan)}"
    token = f"{signed}.{b64(signing.sign(signed.encode()))}"
    assert await refusal(issuer, token) == "token_malformed"


@pytest.mark.parametrize("kid", [ABSENT, 7, "", "k" * 257])
async def test_the_key_id_must_be_a_short_string(
    stub: StubIssuer, issuer: Issuer, kid: Any
) -> None:
    assert await refusal(issuer, stub.token(header={"kid": kid})) == "token_malformed"
