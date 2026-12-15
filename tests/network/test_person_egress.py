"""A connection that carries the signed-in person's own token (CONTRACT-017, CONTRACT-029)."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from batten.network.egress import (
    Caps,
    Connection,
    EgressError,
    RawResponse,
    create_egress,
    parse_connections,
)

TOKEN = "fabricated-person-token"
HOST = "api.example.com"
HOSTS = frozenset({HOST})
OPEN = Caps(approved_hosts=HOSTS, person_hosts={"crm": HOSTS})


class Service:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send(self, **kwargs: Any) -> RawResponse:
        self.calls.append(kwargs)
        return RawResponse(200, {}, b"ok")


class Audit:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    async def observe(
        self, connection: str, method: str, status: int | str, duration_ms: int
    ) -> None:
        self.log.append(f"{connection} {method} {status}")


def specs(audience: str = "crm") -> Any:
    auth = {"person": {"audience": audience}}
    return parse_connections([
        {"id": "crm", "host": HOST, "methods": ["GET", "POST"], "auth": auth}
    ])


def connection(
    person: Callable[[str, str], Awaitable[str | None]], service: Service, **more: Any
) -> Connection:
    caps = more.pop("caps", OPEN)
    return create_egress(specs(), service, caps, person=person, **more).connection(
        "crm"
    )


async def test_the_host_asks_for_the_token_after_recording_the_call() -> None:
    log: list[str] = []
    service = Service()

    async def person(audience: str, host: str) -> str | None:
        log.append(f"asked for {audience} at {host}")
        return TOKEN

    crm = connection(person, service, authority=Audit(log))
    await crm.request("POST", "/leads", json={"n": 1})
    assert service.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert log == [
        "crm POST started",
        "asked for crm at api.example.com",
        "crm POST 200",
    ]
    with pytest.raises(EgressError, match="invalid_request"):
        await crm.request("GET", "/", headers={"authorization": "Bearer mine"})


async def test_nobody_signed_in_is_refused_and_nothing_is_sent() -> None:
    log: list[str] = []
    service = Service()

    async def nobody(audience: str, host: str) -> str | None:
        return None

    crm = connection(nobody, service, authority=Audit(log))
    with pytest.raises(EgressError) as refused:
        await crm.request("GET", "/leads")
    assert refused.value.code == "permission_denied"
    assert service.calls == []
    assert log == ["crm GET started", "crm GET permission_denied"]


async def test_a_failed_exchange_names_no_cause() -> None:
    service = Service()

    async def broken(audience: str, host: str) -> str | None:
        raise RuntimeError(f"could not exchange {TOKEN}")

    async def injected(audience: str, host: str) -> str | None:
        return f"{TOKEN}\r\nX-Other: 1"

    async def slow(audience: str, host: str) -> str | None:
        await asyncio.sleep(5)
        return TOKEN

    quick = Caps(20, approved_hosts=HOSTS, person_hosts={"crm": HOSTS})
    for person, caps, code in (
        (broken, OPEN, "egress_failed"),
        (injected, OPEN, "egress_failed"),
        (slow, quick, "egress_limit"),
    ):
        with pytest.raises(EgressError) as refused:
            await connection(person, service, caps=caps).request("GET", "/")
        assert refused.value.code == code
        shown = "".join(traceback.format_exception(refused.value))
        assert "could not exchange" not in shown and "X-Other" not in shown
    assert service.calls == []


async def test_getting_the_token_counts_against_the_deadline() -> None:
    service = Service()

    async def person(audience: str, host: str) -> str | None:
        await asyncio.sleep(0.05)
        return TOKEN

    await connection(person, service).request("GET", "/")
    assert 0 < service.calls[0]["timeout_ms"] <= 10_000 - 50


async def test_each_request_asks_whether_the_pair_is_still_approved() -> None:
    asked: list[tuple[str, str | None, str | None]] = []
    service, live = Service(), [True]

    async def person(audience: str, host: str) -> str | None:
        return TOKEN

    async def permit(host: str, purpose: str | None, audience: str | None) -> bool:
        asked.append((host, purpose, audience))
        return live[0]

    crm = connection(person, service, permit=permit)
    await crm.request("GET", "/")
    live[0] = False
    with pytest.raises(EgressError, match="permission_denied"):
        await crm.request("GET", "/")
    assert asked == [(HOST, None, "crm")] * 2 and len(service.calls) == 1


def test_admission_needs_a_source_and_an_approved_pair() -> None:
    async def person(audience: str, host: str) -> str | None:
        return TOKEN

    create_egress(specs(), Service(), OPEN, person=person)
    for caps, source in (
        (OPEN, None),
        (Caps(approved_hosts=HOSTS), person),
        (Caps(approved_hosts=HOSTS, secret_hosts={"crm": HOSTS}), person),
        (
            Caps(
                approved_hosts=HOSTS,
                person_hosts={"crm": frozenset({"other.example.com"})},
            ),
            person,
        ),
    ):
        with pytest.raises(EgressError, match="capability_unavailable"):
            create_egress(specs(), Service(), caps, person=source)


@pytest.mark.parametrize(
    "auth",
    [
        {},
        {"person": {}},
        {"person": {"audience": "Not A Slug"}},
        {"person": {"audience": "crm@evil"}},
        {"person": {"audience": "crm", "host": HOST}},
        {"person": {"purpose": "crm"}},
        {"secret": {"audience": "crm"}},
        {"person": {"audience": "crm"}, "secret": {"purpose": "crm"}},
        {"application": {"audience": "crm"}},
        "person",
    ],
)
def test_a_malformed_auth_is_refused(auth: object) -> None:
    with pytest.raises(EgressError, match="invalid_requirement"):
        parse_connections([
            {"id": "crm", "host": HOST, "methods": ["GET"], "auth": auth}
        ])
