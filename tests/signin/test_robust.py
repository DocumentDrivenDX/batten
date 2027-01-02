from __future__ import annotations

import asyncio
import random

import pytest
from batten.hosting.signin import (
    Answer,
    Issuer,
    Refused,
)
from batten.hosting.signin._token import parse
from support.oidc_issuer import (
    CLIENT,
    DISCOVERY_PATH,
    ISSUER,
    KEYS_PATH,
    Clock,
    SigningKey,
    StubIssuer,
    b64,
    forge,
    refusal,
    rsa_key,
    unb64,
)

NESTED = b"[" * 60_000
DEEP_OBJECT = b'{"a":' * 12_000 + b"1" + b"}" * 12_000


@pytest.mark.parametrize("body", [NESTED, DEEP_OBJECT])
async def test_a_nested_discovery_answer_is_a_failed_fetch(
    stub: StubIssuer, cold: Issuer, body: bytes
) -> None:
    stub.bodies[DISCOVERY_PATH] = body
    assert await cold.tick() == 1
    assert cold.ready is False
    assert await refusal(cold, stub.token()) == "issuer_keys"


@pytest.mark.parametrize("body", [NESTED, DEEP_OBJECT])
async def test_a_nested_key_answer_keeps_the_old_set_and_the_fetch_going(
    stub: StubIssuer, issuer: Issuer, clock: Clock, body: bytes
) -> None:
    stub.bodies[KEYS_PATH] = body
    clock.now += 3600
    assert await issuer.tick() == 1
    clock.now += 1
    assert await issuer.tick() == 2
    assert issuer.ready is True
    await issuer.verify(stub.token(), "nonce-1")
    del stub.bodies[KEYS_PATH]
    clock.now += 2
    assert await issuer.tick() == 3600


async def test_the_background_loop_survives_a_transport_that_raises(
    stub: StubIssuer, clock: Clock
) -> None:
    calls = 0

    async def broken(url: str) -> Answer:
        nonlocal calls
        calls += 1
        raise RuntimeError("anything")

    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock.now += seconds
        if len(waits) == 4:
            raise asyncio.CancelledError

    issuer = Issuer(ISSUER, CLIENT, broken, clock, sleep=sleep)
    with pytest.raises(asyncio.CancelledError):
        await issuer.run()
    assert waits == [1, 2, 4, 8]
    assert calls == 4


@pytest.mark.parametrize("name", ["exp", "iat", "nbf"])
@pytest.mark.parametrize(
    "text",
    ["9" * 400, "1" + "0" * 31, "1e400", "-1e400", "NaN", "Infinity", "-Infinity"],
)
async def test_numbers_that_are_not_finite_or_are_too_long_are_malformed(
    stub: StubIssuer, issuer: Issuer, name: str, text: str
) -> None:
    claims = stub.claims()
    head = {"alg": "RS256", "kid": "key-1"}
    token = forge(head, {**claims, name: ABSENT_NUMBER}, stub.signing.sign)
    raw = unb64(token.split(".")[1]).replace(b'"__number__"', text.encode())
    signed = f"{token.split('.')[0]}.{b64(raw)}"
    token = f"{signed}.{b64(stub.signing.sign(signed.encode()))}"
    assert await refusal(issuer, token) == "token_malformed"
    with pytest.raises(Refused) as raised:
        parse(token)
    assert raised.value.reason == "token_malformed"


ABSENT_NUMBER = "__number__"


async def test_a_lone_surrogate_in_any_string_is_malformed(
    stub: StubIssuer, issuer: Issuer
) -> None:
    for name, value in (
        ("nonce", "\ud800"),
        ("email", "a\ud800@x.test"),
        ("sub", "a\udfffb"),
        ("extra", ["\ud83d"]),
    ):
        token = stub.token(claims={name: value})
        assert await refusal(issuer, token) == "token_malformed", name
        with pytest.raises(Refused):
            parse(token)
    odd = stub.token(header={"kid": "key-1", "x": "\ud800"})
    assert await refusal(issuer, odd) == "token_malformed"


async def test_a_paired_surrogate_escape_is_a_character_and_is_accepted(
    stub: StubIssuer, issuer: Issuer
) -> None:
    token = await issuer.verify(
        stub.token(claims={"email": "a\U0001f600@x.test"}), "nonce-1"
    )
    assert token.email == "a\U0001f600@x.test"


async def test_a_non_canonical_base64url_signature_is_malformed(
    stub: StubIssuer, issuer: Issuer
) -> None:
    head, payload, signature = stub.token().split(".")
    assert len(signature) % 4 in (2, 3)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    last = alphabet.index(signature[-1])
    twin = signature[:-1] + alphabet[last ^ 1]
    assert unb64(twin) == unb64(signature)
    assert await refusal(issuer, f"{head}.{payload}.{twin}") == "token_malformed"


async def test_no_mutation_of_a_token_raises_anything_but_a_refusal(
    stub: StubIssuer, issuer: Issuer
) -> None:
    good = stub.token()
    generator = random.Random(7)
    for _ in range(1500):
        raw = bytearray(good.encode())
        for _ in range(generator.randint(1, 4)):
            raw[generator.randrange(len(raw))] = generator.choice(b'AZaz09-_.{}[]"\\:,')
        try:
            await issuer.verify(raw.decode("ascii", "replace"), "nonce-1")
        except Refused:
            pass


KEY_CASES = {
    "e=3": (2048, 3),
    "e=17": (2048, 17),
    "e over 2^32": (2048, 2**32 + 1),
}


@pytest.mark.parametrize("case", KEY_CASES)
async def test_a_key_with_an_exponent_outside_the_range_is_left_out(
    stub: StubIssuer, case: str
) -> None:
    bits, exponent = KEY_CASES[case]
    odd = SigningKey("odd", rsa_key(bits, 11, exponent))
    stub.published[:] = [odd.jwk()]
    issuer = Issuer(ISSUER, CLIENT, stub.transport, stub.clock)
    await issuer.tick()
    assert await refusal(issuer, stub.token(key=odd)) == "token_signature"


async def test_the_rules_would_accept_the_same_keys_in_range(
    stub: StubIssuer, issuer: Issuer
) -> None:
    good = SigningKey("key-1", rsa_key(2048, 0))
    assert (await issuer.verify(stub.token(key=good), "nonce-1")).subject


async def test_an_even_exponent_is_left_out(stub: StubIssuer) -> None:
    key = SigningKey("key-1", rsa_key(2048, 0))
    jwk = key.jwk(e=b64((65538).to_bytes(3, "big")))
    stub.published[:] = [jwk]
    issuer = Issuer(ISSUER, CLIENT, stub.transport, stub.clock)
    await issuer.tick()
    assert issuer.ready is True
    assert await refusal(issuer, stub.token(key=key)) == "token_signature"


async def test_a_huge_modulus_is_left_out(stub: StubIssuer) -> None:
    huge = SigningKey("huge", rsa_key(8200, 12))
    stub.published[:] = [huge.jwk(), SigningKey("key-1", rsa_key(2048, 0)).jwk()]
    issuer = Issuer(ISSUER, CLIENT, stub.transport, stub.clock)
    await issuer.tick()
    assert await refusal(issuer, stub.token(key=huge)) == "token_signature"
    await issuer.verify(stub.token(), "nonce-1")


async def test_a_key_that_cannot_be_decoded_is_left_out_not_fatal(
    stub: StubIssuer, cold: Issuer
) -> None:
    good = stub.published[0]
    for broken in ({"n": "A"}, {"e": "A"}, {"n": ""}, {"n": 7}, {"n": "AA=="}):
        stub.published[:] = [{**good, "kid": "bad", **broken}, good]
        issuer = Issuer(ISSUER, CLIENT, stub.transport, stub.clock)
        await issuer.tick()
        assert issuer.ready is True
        await issuer.verify(stub.token(), "nonce-1")


@pytest.mark.parametrize(
    "body",
    [
        b'{"keys":[],"keys":[1]}',
        b'{"keys":[],"x":NaN}',
        b'{"keys":[],"x":1e400}',
        b'{"keys":[],"x":"\\ud800"}',
        b"[]",
        b"",
    ],
)
async def test_the_key_document_is_read_as_strictly_as_a_token(
    stub: StubIssuer, cold: Issuer, body: bytes
) -> None:
    stub.bodies[KEYS_PATH] = body
    await cold.tick()
    assert cold.ready is False


@pytest.mark.parametrize(
    "body",
    [b'{"issuer":"x","issuer":"y"}', b'{"a":NaN}', b'{"a":"\\udc00"}'],
)
async def test_the_discovery_document_is_read_as_strictly_as_a_token(
    stub: StubIssuer, cold: Issuer, body: bytes
) -> None:
    stub.bodies[DISCOVERY_PATH] = body
    await cold.tick()
    assert cold.ready is False
    assert cold.endpoints is None


async def test_a_duplicate_member_is_not_taken_from_a_good_discovery(
    stub: StubIssuer, cold: Issuer
) -> None:
    good = stub.discovery()
    from support.oidc_issuer import dumps

    text = dumps(good)[:-1] + b',"issuer":"https://other.example"}'
    stub.bodies[DISCOVERY_PATH] = text
    await cold.tick()
    assert cold.endpoints is None


async def test_a_failed_rediscovery_does_not_stop_the_keys(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    stub.cache_control = "max-age=99999999"
    clock.now += 3600
    await issuer.tick()
    clock.now += 24 * 3600 - 3600
    stub.bodies[DISCOVERY_PATH] = b"{}"
    keys_before = stub.fetched(KEYS_PATH)
    stub.rotate(1)
    assert await issuer.tick() == 1
    assert stub.fetched(KEYS_PATH) == keys_before + 1
    await issuer.verify(stub.token(), "nonce-1")
    del stub.bodies[DISCOVERY_PATH]
    clock.now += 1
    await issuer.tick()
    assert stub.fetched(DISCOVERY_PATH) >= 3


async def test_the_key_refresh_is_not_later_than_the_discovery_deadline(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    stub.cache_control = "max-age=99999999"
    clock.now += 3600
    assert await issuer.tick() == 24 * 3600 - 3600
