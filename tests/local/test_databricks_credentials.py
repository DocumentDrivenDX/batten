"""How long the host holds a person's own token, for whom, and for what (CONTRACT-017)."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import MutableMapping
from contextlib import suppress
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from batten.contracts import Actor
from batten.hosting.databricks._capabilities import person_purposes
from batten.hosting.databricks._credentials import covers, read_claims
from batten.hosting.databricks._environment import token_seconds_from_environment
from batten.hosting.databricks._gate import RequestGate
from batten.hosting.databricks.identity import (
    DatabricksPersonIdentities,
    ForwardedCredentials,
    TokenVault,
)
from starlette.background import BackgroundTask
from starlette.responses import Response

TOKEN = "fabricated-person-token"
HOST = "batten-test.example.databricksapps.com"
PERSON = Actor("user:ana@example.org", session="123@456")
PEOPLE: dict[str, dict[str, object]] = {
    f"user:{name}@example.org": {
        "id": number,
        "email": f"{name}@example.org",
        "roles": ["member"],
    }
    for name, number in (("ana", "123@456"), ("ben", "789@456"))
}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def jwt(**claims: object) -> str:
    def part(value: object) -> str:
        raw = base64.urlsafe_b64encode(json.dumps(value).encode())
        return raw.decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.c2ln"


def test_the_vault_hands_the_token_to_one_person() -> None:
    vault = TokenVault()
    credentials = ForwardedCredentials(vault)
    assert (
        repr(vault) == "TokenVault()" and repr(credentials) == "ForwardedCredentials()"
    )
    with vault.hold(PERSON, TOKEN):
        assert vault.token_for(PERSON) == TOKEN
        # A storage call names its person without a session.
        assert vault.token_for(Actor(PERSON.subject)) == TOKEN
        for other in (
            replace(PERSON, session="9@9"),
            replace(PERSON, kind="batch"),
            Actor("user:ben@example.org"),
        ):
            assert vault.token_for(other) is None
    assert vault.token_for(PERSON) is None
    with vault.hold(PERSON, None):
        assert vault.token_for(PERSON) is None


def test_a_hold_ends_at_the_ceiling_or_before_the_token_expires() -> None:
    clock, wall = Clock(), Clock()
    vault = TokenVault(900.0, clock, wall)
    for token, lasts in (
        (TOKEN, 900.0),
        (jwt(sub="x"), 900.0),
        (jwt(exp="soon"), 900.0),
        (jwt(exp=float("inf")), 900.0),
        (jwt(exp=1000 + 3600), 900.0),
        (jwt(exp=1000 + 300), 270.0),
    ):
        clock.now = 5.0
        with vault.hold(PERSON, token):
            clock.now = 5.0 + lasts - 0.5
            assert vault.token_for(PERSON) == token
            clock.now = 5.0 + lasts
            assert vault.token_for(PERSON) is None
    for stale in (jwt(exp=1000 + 29), jwt(exp=-1e308)):
        with vault.hold(PERSON, stale):
            assert vault.token_for(PERSON) is None
    with pytest.raises(ValueError):
        TokenVault(0)


@pytest.mark.parametrize(
    "token", ["", "a.b", "a.!!.c", "a.bm90IGpzb24.c", "a.W10.c", "a.é.c"]
)
def test_a_token_that_is_not_a_readable_jwt_says_nothing(token: str) -> None:
    claims = read_claims(token)
    assert claims.expires is None and claims.scopes is None


async def test_work_that_outlives_the_request_loses_the_token() -> None:
    vault, left = TokenVault(), asyncio.Event()
    seen: list[str | None] = []

    async def background(ask: ForwardedCredentials) -> None:
        source = ask.source(PERSON)
        seen.append(await source())
        await left.wait()
        seen.append(await source())

    with vault.hold(PERSON, TOKEN):
        task = asyncio.create_task(background(ForwardedCredentials(vault)))
        await asyncio.sleep(0)
    left.set()
    await task
    assert seen == [TOKEN, None]


def gated(app: Any, clock: Clock) -> RequestGate:
    identities = DatabricksPersonIdentities(PEOPLE, {}, clock=clock)
    return RequestGate(app, identities, HOST, f"https://{HOST}", lambda: None, {})


async def get(
    app: Any, name: str, number: str, token: str, broken: bool = False
) -> None:
    incoming = iter([{"type": "http.request", "body": b"", "more_body": False}])

    async def receive() -> dict[str, Any]:
        return next(incoming, {"type": "http.disconnect"})

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        elif broken:
            raise OSError("fabricated: the client has gone")

    pairs = {
        "x-forwarded-email": f"{name}@example.org",
        "x-forwarded-user": number,
        "x-forwarded-access-token": token,
        "x-forwarded-host": HOST,
    }
    headers = [(k.encode(), v.encode()) for k, v in pairs.items()]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": headers,
    }
    await app(scope, receive, send)


async def test_two_people_streaming_for_two_minutes_each_keep_their_own_token() -> None:
    """The operator's binding holds its own `ForwardedCredentials`, as a files binding does."""
    clock, both, operator = Clock(), asyncio.Barrier(2), ForwardedCredentials()
    seen: dict[str, list[str | None]] = {}

    async def stream(scope: Any, receive: Any, send: Any) -> None:
        actor = scope["state"]["actor"]
        mine = seen.setdefault(actor.subject, [])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        for _ in range(4):
            await both.wait()
            mine.append(await operator.credential(actor))
            await send({
                "type": "http.response.body",
                "body": b"data: x\n\n",
                "more_body": True,
            })
            if actor.subject == PERSON.subject:
                clock.now += 40
        await send({"type": "http.response.body", "body": b""})

    app = gated(stream, clock)
    await asyncio.gather(
        get(app, "ana", "123@456", "token-ana"), get(app, "ben", "789@456", "token-ben")
    )
    assert seen == {
        "user:ana@example.org": ["token-ana"] * 4,
        "user:ben@example.org": ["token-ben"] * 4,
    }
    assert clock.now == 1160.0


async def test_a_client_that_leaves_ends_the_hold() -> None:
    held, started = ForwardedCredentials(), asyncio.Event()
    tasks: list[asyncio.Task[str | None]] = []

    async def wait(scope: Any, receive: Any, send: Any) -> None:
        async def later() -> str | None:
            with suppress(TimeoutError):
                await asyncio.wait_for(asyncio.Event().wait(), 0.05)
            return await held.credential(PERSON)

        tasks.append(asyncio.create_task(later()))
        started.set()
        await asyncio.Event().wait()

    request = asyncio.create_task(
        get(gated(wait, Clock()), "ana", "123@456", "token-ana")
    )
    await started.wait()
    request.cancel()
    with suppress(asyncio.CancelledError):
        await request
    assert await tasks[0] is None


@pytest.mark.parametrize(
    "last",
    [
        {"type": "http.response.body", "body": b"x"},
        {"type": "http.response.zerocopysend", "file": 1},
        {"type": "http.response.pathsend", "path": "/fabricated"},
    ],
)
async def test_work_after_the_response_does_not_have_the_token(
    last: dict[str, Any],
) -> None:
    held = ForwardedCredentials()
    seen: list[str | None] = []

    async def respond(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"x", "more_body": True})
        seen.append(await held.credential(PERSON))
        await send(last)
        seen.append(await held.credential(PERSON))

    await get(gated(respond, Clock()), "ana", "123@456", "token-ana")
    assert seen == ["token-ana", None]


async def test_a_background_task_of_a_response_does_not_have_the_token() -> None:
    held = ForwardedCredentials()
    seen: list[str | None] = []

    async def note() -> None:
        seen.append(await held.credential(PERSON))

    async def respond(scope: Any, receive: Any, send: Any) -> None:
        await note()
        await Response("x", background=BackgroundTask(note))(scope, receive, send)

    await get(gated(respond, Clock()), "ana", "123@456", "token-ana")
    assert seen == ["token-ana", None]


async def test_a_client_seen_to_leave_ends_the_hold() -> None:
    held = ForwardedCredentials()
    seen: list[str | None] = []

    async def listen(scope: Any, receive: Any, send: Any) -> None:
        assert (await receive())["type"] == "http.request"
        seen.append(await held.credential(PERSON))
        assert (await receive())["type"] == "http.disconnect"
        seen.append(await held.credential(PERSON))

    await get(gated(listen, Clock()), "ana", "123@456", "token-ana")
    assert seen == ["token-ana", None]


async def test_a_send_that_fails_ends_the_hold() -> None:
    held = ForwardedCredentials()
    seen: list[str | None] = []

    async def stream(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        with pytest.raises(OSError, match="fabricated"):
            await send({"type": "http.response.body", "body": b"", "more_body": True})
        seen.append(await held.credential(PERSON))

    await get(gated(stream, Clock()), "ana", "123@456", "token-ana", broken=True)
    assert seen == [None]


def test_the_scope_report_says_what_the_token_lacks() -> None:
    credentials = ForwardedCredentials()
    purposes = ("governed", "files", "model")

    def report(token: str | None) -> dict[str, str]:
        with TokenVault().hold(PERSON, token):
            found = credentials.scopes(PERSON, purposes)
        assert {k: v["scope"] for k, v in found.items()} == {
            "governed": "sql",
            "files": "files",
            "model": "model-serving",
        }
        return {k: v["status"] for k, v in found.items()}

    assert report(jwt(scope="sql:read iam.current-user:read")) == {
        "governed": "granted",
        "files": "missing",
        "model": "missing",
    }
    assert report(jwt(scp=["files", "model-serving"])) == {
        "governed": "missing",
        "files": "granted",
        "model": "granted",
    }
    assert set(report(jwt(scope="all-apis")).values()) == {"granted"}
    for silent in (TOKEN, None, jwt(scope=7)):
        assert set(report(silent).values()) == {"unknown"}
    assert covers(frozenset({"sqlite"}), "sql") == "missing"


def test_the_report_covers_only_what_the_release_uses() -> None:
    def uses(settings: set[str], **bindings: object) -> set[str]:
        given = (
            SimpleNamespace(governed=None, storage=None, model=None)
            if bindings
            else None
        )
        for name, value in bindings.items():
            setattr(given, name, value)
        release = SimpleNamespace(
            settings=dict.fromkeys(settings)
            | ({"model": {"aliases": [{"id": "draft"}]}} if "model" in settings else {})
        )
        return set(person_purposes(cast(Any, release), cast(Any, given)))

    def stores(mode: str) -> object:
        return SimpleNamespace(
            resources={"local": object(), "v": SimpleNamespace(credential_mode=mode)}
        )

    assert uses({"governed_data"}) == set()
    assert uses({"governed_data"}, governed=object()) == {"governed"}
    assert uses(set(), governed=object(), storage=stores("app")) == set()
    assert uses(set(), storage=stores("person")) == {"files"}

    def aliases(**identities: str) -> object:
        bound = {k: SimpleNamespace(identity=v) for k, v in identities.items()}
        return SimpleNamespace(aliases=bound)

    assert uses({"model"}, model=aliases(draft="caller")) == {"model"}
    assert uses({"model"}, model=aliases(draft="application", other="caller")) == set()
    assert uses(set(), model=aliases(draft="caller")) == set()
    assert uses({"model"}, governed=object()) == set()


def test_the_operator_sets_the_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BATTEN_PERSON_TOKEN_SECONDS", raising=False)
    assert token_seconds_from_environment() == 900.0
    monkeypatch.setenv("BATTEN_PERSON_TOKEN_SECONDS", "60")
    assert token_seconds_from_environment() == 60.0
    for bad in ("0", "3601", "-1", "1.5", "٣"):
        monkeypatch.setenv("BATTEN_PERSON_TOKEN_SECONDS", bad)
        with pytest.raises(ValueError):
            token_seconds_from_environment()
