from __future__ import annotations

import asyncio
from typing import Any

import pytest
from batten.hosting.signin import (
    Answer,
    Endpoints,
    Failure,
    Issuer,
    Refused,
    TransportError,
)
from batten.hosting.signin._token import parse
from support.oidc_issuer import (
    CLIENT,
    DISCOVERY_PATH,
    ISSUER,
    KEYS_PATH,
    Clock,
    StubIssuer,
    refusal,
)


class Gate:
    def __init__(self, stub: StubIssuer) -> None:
        self.stub, self.open = stub, asyncio.Event()
        self.blocking = False
        self.started = asyncio.Event()

    async def __call__(self, url: str) -> Answer:
        if self.blocking:
            self.started.set()
            await self.open.wait()
        return await self.stub.transport(url)


async def test_a_sign_in_does_not_wait_for_a_refresh_in_flight(
    stub: StubIssuer, clock: Clock
) -> None:
    gate = Gate(stub)
    issuer = Issuer(ISSUER, CLIENT, gate, clock)
    await issuer.tick()
    clock.now += 3600
    gate.blocking = True
    refresh = asyncio.ensure_future(issuer.tick())
    await gate.started.wait()
    token = await asyncio.wait_for(issuer.verify(stub.token(), "nonce-1"), 1)
    assert token.subject == "person-1"
    assert not refresh.done()
    gate.open.set()
    await refresh


async def test_an_unknown_key_id_waits_for_one_shared_fetch(
    stub: StubIssuer, clock: Clock
) -> None:
    gate = Gate(stub)
    issuer = Issuer(ISSUER, CLIENT, gate, clock)
    await issuer.tick()
    clock.now += 301
    stub.rotate(1)
    gate.blocking = True
    first = asyncio.ensure_future(issuer.verify(stub.token(), "nonce-1"))
    await gate.started.wait()
    second = asyncio.ensure_future(issuer.verify(stub.token(), "nonce-1"))
    await asyncio.sleep(0)
    gate.open.set()
    assert (await first).subject == "person-1"
    assert await refusal_of(second) == "token_signature"
    assert stub.fetched(KEYS_PATH) == 2


async def refusal_of(task: Any) -> str:
    try:
        await task
    except Refused as raised:
        return raised.reason
    raise AssertionError("not refused")


def test_a_fragment_on_the_issuer_url_is_refused() -> None:
    with pytest.raises(ValueError):
        Issuer(ISSUER + "#x", CLIENT, StubIssuer(Clock()).transport)


def nested(depth: int) -> Any:
    value: Any = 1
    for _ in range(depth):
        value = [value]
    return value


async def test_nesting_deeper_than_32_is_malformed(
    stub: StubIssuer, issuer: Issuer
) -> None:
    await issuer.verify(stub.token(claims={"x": nested(31)}), "nonce-1")
    assert await refusal(issuer, stub.token(claims={"x": nested(32)})) == (
        "token_malformed"
    )
    with pytest.raises(Refused):
        parse(stub.token(claims={"x": nested(32)}))


async def test_brackets_and_quotes_inside_strings_are_not_nesting(
    stub: StubIssuer, issuer: Issuer
) -> None:
    text = '"' + "[" * 40 + "\\" + '"' + "[" * 40
    await issuer.verify(stub.token(claims={"x": text}), "nonce-1")


async def test_a_change_of_endpoints_is_reported_once(
    stub: StubIssuer, clock: Clock
) -> None:
    seen: list[tuple[Endpoints, Endpoints]] = []
    issuer = Issuer(
        ISSUER, CLIENT, stub.transport, clock, changed=lambda a, b: seen.append((a, b))
    )
    stub.cache_control = "max-age=99999999"
    await issuer.tick()
    clock.now += 24 * 3600
    await issuer.tick()
    assert seen == []
    stub.discovery_changes = {"jwks_uri": "https://other.example/keys"}
    clock.now += 24 * 3600
    await issuer.tick()
    assert [(a.jwks, b.jwks) for a, b in seen] == [
        ("https://issuer.example" + KEYS_PATH, "https://other.example/keys")
    ]


async def test_a_callback_that_raises_does_not_stop_the_refresh(
    stub: StubIssuer, clock: Clock
) -> None:
    def boom(old: Endpoints, new: Endpoints) -> None:
        raise RuntimeError("audit down")

    issuer = Issuer(ISSUER, CLIENT, stub.transport, clock, changed=boom)
    await issuer.tick()
    stub.discovery_changes = {"token_endpoint": "https://issuer.example/token2"}
    clock.now += 24 * 3600
    stub.cache_control = None
    assert await issuer.tick() == 3600
    assert issuer.failure is None
    assert issuer.endpoints is not None
    assert issuer.endpoints.token.endswith("/token2")


async def test_an_unexpected_error_while_checking_is_a_refusal(
    stub: StubIssuer, issuer: Issuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr("batten.hosting.signin._issuer.check", boom)
    assert await refusal(issuer, stub.token()) == "token_malformed"


async def test_a_claim_that_is_not_text_is_no_email(
    stub: StubIssuer, issuer: Issuer
) -> None:
    token = await issuer.verify(stub.token(claims={"email": 7}), "nonce-1")
    assert token.email is None


async def test_a_lone_surrogate_in_a_member_name_is_malformed(
    stub: StubIssuer, issuer: Issuer
) -> None:
    token = stub.token(claims={"\ud800": 1})
    assert await refusal(issuer, token) == "token_malformed"
    with pytest.raises(Refused):
        parse(token)


@pytest.mark.parametrize("path", [DISCOVERY_PATH, KEYS_PATH])
async def test_an_error_status_with_a_good_body_is_a_failed_fetch(
    stub: StubIssuer, cold: Issuer, path: str
) -> None:
    if path == KEYS_PATH:
        stub.bodies[path] = b'{"keys":[]}'
    else:
        from support.oidc_issuer import dumps

        stub.bodies[path] = dumps(stub.discovery())
    stub.statuses[path] = 500
    await cold.tick()
    assert cold.ready is False
    assert cold.failure == Failure("status", 500)


MARKER = b"secret-marker-0123"


@pytest.mark.parametrize(
    ("path", "body", "status", "expected"),
    [
        (
            DISCOVERY_PATH,
            b'{"x":"' + MARKER + b'","x":1}',
            200,
            Failure("document", 200),
        ),
        (DISCOVERY_PATH, MARKER, 502, Failure("status", 502)),
        (KEYS_PATH, b'{"keys":[],"z":"' + MARKER + b'"', 200, Failure("document", 200)),
    ],
)
async def test_a_failed_fetch_keeps_its_reason_and_status_and_never_the_body(
    stub: StubIssuer,
    cold: Issuer,
    caplog: pytest.LogCaptureFixture,
    path: str,
    body: bytes,
    status: int,
    expected: Failure,
) -> None:
    stub.bodies[path] = body
    stub.statuses[path] = status
    with caplog.at_level(0):
        await cold.tick()
    assert cold.failure == expected
    assert MARKER.decode() not in repr(cold.failure)
    assert MARKER.decode() not in caplog.text
    assert MARKER.decode() not in repr(vars(cold).get("_failure"))


async def test_a_failure_by_the_transport_is_named_and_clears_on_success(
    stub: StubIssuer, clock: Clock
) -> None:
    stub.down = True
    broken = True

    async def flaky(url: str) -> Answer:
        if broken:
            raise TransportError("connection refused: secret-marker-0123")
        return await stub.transport(url)

    issuer = Issuer(ISSUER, CLIENT, flaky, clock)
    await issuer.tick()
    assert issuer.failure == Failure("transport", None)
    broken = False
    stub.down = False
    clock.now += 1
    await issuer.tick()
    assert issuer.failure is None


async def test_a_sign_in_that_gives_up_does_not_cancel_the_shared_fetch(
    stub: StubIssuer, clock: Clock
) -> None:
    gate = Gate(stub)
    issuer = Issuer(ISSUER, CLIENT, gate, clock)
    await issuer.tick()
    clock.now += 301
    stub.rotate(1)
    gate.blocking = True
    waiter = asyncio.ensure_future(issuer.verify(stub.token(), "nonce-1"))
    await gate.started.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    gate.blocking = False
    gate.open.set()
    await asyncio.sleep(0.05)
    assert stub.fetched(KEYS_PATH) == 2
    assert (await issuer.verify(stub.token(), "nonce-1")).subject == "person-1"
    assert stub.fetched(KEYS_PATH) == 2
