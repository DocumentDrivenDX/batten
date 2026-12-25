from __future__ import annotations

import asyncio
from typing import Any

import pytest
from batten.hosting.signin import Issuer
from support.oidc_issuer import (
    ABSENT,
    CLIENT,
    DISCOVERY_PATH,
    ISSUER,
    KEYS_PATH,
    Clock,
    SigningKey,
    StubIssuer,
    refusal,
    rsa_key,
)


async def test_nothing_is_fetched_until_the_background_task_runs(
    stub: StubIssuer, cold: Issuer
) -> None:
    assert await refusal(cold, stub.token()) == "issuer_keys"
    assert cold.ready is False
    assert stub.requests == []


async def test_the_first_tick_fetches_discovery_and_keys(
    stub: StubIssuer, cold: Issuer
) -> None:
    wait = await cold.tick()
    assert cold.ready is True
    assert stub.requests == [DISCOVERY_PATH, KEYS_PATH]
    assert wait == 3600
    endpoints = cold.endpoints
    assert endpoints is not None
    assert endpoints.authorization == "https://issuer.example/tenant-1/authorize"
    assert endpoints.token == "https://issuer.example/tenant-1/token"
    assert endpoints.jwks == "https://issuer.example" + KEYS_PATH
    assert endpoints.end_session == "https://issuer.example/tenant-1/logout"


async def test_a_tick_before_the_refresh_is_due_fetches_nothing(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    clock.now += 100
    assert await issuer.tick() == 3600 - 100
    assert stub.fetched(KEYS_PATH) == 1


async def test_the_background_task_refreshes_when_the_set_lapses(
    stub: StubIssuer, cold: Issuer, clock: Clock
) -> None:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock.now += seconds
        if len(waits) == 3:
            raise asyncio.CancelledError

    issuer = Issuer(ISSUER, CLIENT, stub.transport, clock, sleep=sleep)
    with pytest.raises(asyncio.CancelledError):
        await issuer.run()
    assert waits == [3600.0, 3600.0, 3600.0]
    assert stub.fetched(KEYS_PATH) == 3
    assert stub.fetched(DISCOVERY_PATH) == 1
    await issuer.verify(stub.token(), "nonce-1")


async def test_an_issuer_that_is_down_at_start_is_retried_with_backoff(
    stub: StubIssuer, cold: Issuer, clock: Clock
) -> None:
    stub.down = True
    waits = []
    for _ in range(12):
        waits.append(await cold.tick())
        clock.now += waits[-1]
    assert waits == [1, 2, 4, 8, 16, 32, 60, 60, 60, 60, 60, 60]
    assert cold.ready is False
    assert await refusal(cold, stub.token()) == "issuer_keys"
    stub.down = False
    await cold.tick()
    assert cold.ready is True
    await cold.verify(stub.token(), "nonce-1")
    stub.down = True
    clock.now += 3600
    assert await cold.tick() == 1


async def test_a_failed_fetch_keeps_the_old_set_and_readiness(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    stub.down = True
    clock.now += 3601
    assert await issuer.tick() == 1
    assert issuer.ready is True
    await issuer.verify(stub.token(), "nonce-1")
    stub.rotate(1)
    assert await refusal(issuer, stub.token()) == "token_signature"
    stub.down = False
    clock.now += 1
    await issuer.tick()
    await issuer.verify(stub.token(), "nonce-1")


async def test_an_unknown_key_id_is_refused_with_one_fetch_in_the_window(
    stub: StubIssuer, issuer: Issuer
) -> None:
    unknown = SigningKey("unknown", rsa_key(2048, 4))
    for _ in range(5):
        assert await refusal(issuer, stub.token(key=unknown)) == "token_signature"
    assert stub.fetched(KEYS_PATH) == 1
    assert stub.fetched(DISCOVERY_PATH) == 1


async def test_made_up_key_ids_cost_one_fetch_per_window(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    clock.now += 301
    for n in range(20):
        unknown = SigningKey(f"made-up-{n}", rsa_key(2048, 4))
        assert await refusal(issuer, stub.token(key=unknown)) == "token_signature"
    assert stub.fetched(KEYS_PATH) == 2
    clock.now += 301
    for n in range(20):
        unknown = SigningKey(f"made-up-{n}", rsa_key(2048, 4))
        assert await refusal(issuer, stub.token(key=unknown)) == "token_signature"
    assert stub.fetched(KEYS_PATH) == 3


async def test_a_rotated_key_is_taken_up_after_the_window(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    stub.rotate(1)
    assert await refusal(issuer, stub.token()) == "token_signature"
    assert stub.fetched(KEYS_PATH) == 1
    clock.now += 301
    await issuer.verify(stub.token(), "nonce-1")
    assert stub.fetched(KEYS_PATH) == 2
    assert stub.fetched(DISCOVERY_PATH) == 1


async def test_a_key_that_leaves_the_set_is_gone_at_the_next_fetch(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    old = stub.token()
    await issuer.verify(old, "nonce-1")
    stub.rotate(1)
    stub.published.pop(0)
    clock.now += 3600
    await issuer.tick()
    assert await refusal(issuer, old) == "token_signature"
    await issuer.verify(stub.token(), "nonce-1")


@pytest.mark.parametrize(
    ("cache_control", "held_for"),
    [
        (None, 3600),
        ("max-age=1", 300),
        ("max-age=900", 900),
        ("public, max-age=900, immutable", 900),
        ("max-age=99999999", 24 * 3600),
        ("no-store", 3600),
        ("max-age=abc", 3600),
    ],
)
async def test_the_key_set_is_held_for_its_max_age(
    stub: StubIssuer,
    cold: Issuer,
    clock: Clock,
    cache_control: str | None,
    held_for: int,
) -> None:
    stub.cache_control = cache_control
    assert await cold.tick() == held_for
    clock.now += held_for - 1
    assert await cold.tick() == 1
    assert stub.fetched(KEYS_PATH) == 1
    clock.now += 1
    assert await cold.tick() == held_for
    assert stub.fetched(KEYS_PATH) == 2


async def test_a_key_set_with_two_keys_of_one_kid_is_refused_whole(
    stub: StubIssuer, cold: Issuer, clock: Clock
) -> None:
    stub.published.append(SigningKey("key-1", rsa_key(2048, 9)).jwk())
    await cold.tick()
    assert cold.ready is False
    assert await refusal(cold, stub.token()) == "issuer_keys"
    stub.published.pop()
    clock.now += 1
    await cold.tick()
    await cold.verify(stub.token(), "nonce-1")
    stub.published.append(SigningKey("key-1", rsa_key(2048, 9)).jwk())
    clock.now += 3600
    await cold.tick()
    await cold.verify(stub.token(), "nonce-1")


async def test_discovery_is_fetched_again_after_a_day(
    stub: StubIssuer, issuer: Issuer, clock: Clock
) -> None:
    stub.cache_control = "max-age=99999999"
    clock.now += 3600
    await issuer.tick()
    clock.now += 24 * 3600
    await issuer.tick()
    assert stub.fetched(DISCOVERY_PATH) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"issuer": ISSUER + "/"},
        {"issuer": "https://other.example/tenant-1/v2.0"},
        {"issuer": ABSENT},
        {"jwks_uri": "http://issuer.example/tenant-1/discovery/keys"},
        {"jwks_uri": ABSENT},
        {"token_endpoint": "http://issuer.example/token"},
        {"authorization_endpoint": ABSENT},
        {"authorization_endpoint": "http://issuer.example/authorize"},
        {"end_session_endpoint": "http://issuer.example/logout"},
        {"id_token_signing_alg_values_supported": ["ES256"]},
        {"id_token_signing_alg_values_supported": "RS256"},
    ],
)
async def test_a_discovery_document_that_does_not_fit_is_not_used(
    stub: StubIssuer, cold: Issuer, changes: dict[str, Any]
) -> None:
    stub.discovery_changes = changes
    await cold.tick()
    assert await refusal(cold, stub.token()) == "issuer_keys"
    assert cold.ready is False
    assert cold.endpoints is None
    assert stub.fetched(KEYS_PATH) == 0


async def test_discovery_without_an_end_session_endpoint_is_fine(
    stub: StubIssuer, cold: Issuer
) -> None:
    stub.discovery_changes = {"end_session_endpoint": ABSENT}
    await cold.tick()
    await cold.verify(stub.token(), "nonce-1")
    assert cold.endpoints is not None
    assert cold.endpoints.end_session is None


async def test_a_trailing_slash_issuer_asks_for_discovery_without_a_double_slash(
    clock: Clock,
) -> None:
    stub = StubIssuer(clock, issuer="https://issuer.example/tenant-1/v2.0/")
    issuer = Issuer(stub.issuer, CLIENT, stub.transport, clock)
    await issuer.tick()
    await issuer.verify(stub.token(), "nonce-1")
    assert stub.requests[0] == DISCOVERY_PATH


async def test_a_key_set_that_is_not_a_list_is_not_used(
    stub: StubIssuer, cold: Issuer
) -> None:
    stub.published = "not a list"
    await cold.tick()
    assert cold.ready is False
    assert await refusal(cold, stub.token()) == "issuer_keys"


async def test_a_redirect_from_discovery_or_keys_is_not_followed_or_used(
    stub: StubIssuer, cold: Issuer
) -> None:
    stub.status = 302
    await cold.tick()
    assert cold.ready is False
    assert stub.requests == [DISCOVERY_PATH]


@pytest.mark.parametrize(
    "url",
    [
        "http://issuer.example",
        "https://",
        "https://issuer.example?x=1",
        "https://user@issuer.example",
        "issuer.example",
        "",
    ],
)
def test_the_registered_issuer_must_be_a_plain_https_url(url: str) -> None:
    with pytest.raises(ValueError):
        Issuer(url, CLIENT, StubIssuer(Clock()).transport)


def test_the_client_id_must_not_be_empty() -> None:
    with pytest.raises(ValueError):
        Issuer(ISSUER, "", StubIssuer(Clock()).transport)


@pytest.mark.parametrize(
    ("advertised", "expected"),
    [(True, True), (False, False), (ABSENT, False), ("true", False)],
)
async def test_the_issuer_response_parameter_is_read_from_discovery(
    stub: StubIssuer, cold: Issuer, advertised: Any, expected: bool
) -> None:
    stub.discovery_changes = {
        "authorization_response_iss_parameter_supported": advertised
    }
    await cold.tick()
    assert cold.endpoints is not None
    assert cold.endpoints.iss_parameter is expected
