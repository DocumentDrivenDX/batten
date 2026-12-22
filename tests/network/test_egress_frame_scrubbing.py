"""Cancellation and unexpected callback errors never leave bearer values in frames."""

from __future__ import annotations

import asyncio
import traceback

import pytest
from batten.network.egress import (
    Authority,
    Caps,
    Connection,
    EgressError,
    RawResponse,
    Transport,
    create_egress,
    parse_connections,
)
from batten.network.egress.https import HttpsTransport
from batten.secrets import create_secrets, parse_requirements
from fake_net import PUBLIC, Net, Resolver

HOST = "api.example.com"
HOSTS = frozenset({HOST})
TOKEN = "fabricated-egress-token"


class Source:
    async def read(self, key: str) -> str:
        return TOKEN


class CancellingAudit:
    def __init__(self, when: int | str) -> None:
        self.when = when

    async def observe(
        self,
        connection: str,
        method: str,
        status: int | str,
        duration_ms: int,
        *,
        host: str | None = None,
    ) -> None:
        if status == self.when:
            raise asyncio.CancelledError()


class CancellingTransport:
    async def send(self, **kwargs: object) -> RawResponse:
        del kwargs
        raise asyncio.CancelledError()


def _authenticated(transport: Transport, audit: Authority | None = None) -> Connection:
    secrets = create_secrets(
        parse_requirements([{"purpose": "p", "description": "d"}]),
        {"p": "k"},
        Source(),
    )
    egress = create_egress(
        parse_connections([
            {
                "id": "c",
                "host": HOST,
                "methods": ["GET"],
                "auth": {"secret": {"purpose": "p"}},
            }
        ]),
        transport,
        Caps(approved_hosts=HOSTS, secret_hosts={"p": HOSTS}),
        secrets=secrets,
        authority=audit,
    )
    return egress.connection("c")


def _assert_no_bearer_in_traceback(exc: BaseException) -> None:
    tb = exc.__traceback__
    while tb is not None:
        if "packages/" in tb.tb_frame.f_code.co_filename:
            assert TOKEN not in repr(tb.tb_frame.f_locals)
        tb = tb.tb_next
    shown = "".join(
        traceback.TracebackException.from_exception(exc, capture_locals=True).format()
    )
    assert TOKEN not in shown


async def test_cancel_during_started_audit_clears_bearer_and_propagates() -> None:
    net = Net()
    transport = HttpsTransport(
        resolver=Resolver([PUBLIC]), connect=net.connect, wrap=net.wrap
    )
    conn = _authenticated(transport, CancellingAudit("started"))
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await conn.request("GET", "/x")
    assert net.connects == []
    _assert_no_bearer_in_traceback(cancelled.value)


async def test_cancel_during_transport_and_ending_audit_clears_bearer() -> None:
    with pytest.raises(asyncio.CancelledError) as cancelled:
        await _authenticated(CancellingTransport()).request("GET", "/x")
    _assert_no_bearer_in_traceback(cancelled.value)

    net = Net()
    transport = HttpsTransport(
        resolver=Resolver([PUBLIC]), connect=net.connect, wrap=net.wrap
    )
    with pytest.raises(asyncio.CancelledError) as ending:
        await _authenticated(transport, CancellingAudit(200)).request("GET", "/x")
    _assert_no_bearer_in_traceback(ending.value)


async def test_unexpected_https_callback_error_maps_to_egress_failed_without_worker_frames() -> (
    None
):
    net = Net()

    def boom(address: tuple[str, int], timeout: float):
        raise RuntimeError("custom callback detail")

    transport = HttpsTransport(resolver=Resolver([PUBLIC]), connect=boom, wrap=net.wrap)
    with pytest.raises(EgressError) as error:
        await _authenticated(transport).request("GET", "/x")
    assert error.value.code == "egress_failed"
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    assert "custom callback detail" not in str(error.value)
    assert "custom callback detail" not in "".join(
        traceback.format_exception(error.value)
    )
    _assert_no_bearer_in_traceback(error.value)

    with pytest.raises(EgressError) as direct:
        await transport.send(
            host=HOST,
            method="GET",
            target="/x",
            headers={"Authorization": f"Bearer {TOKEN}"},
            body=None,
            timeout_ms=1000,
            max_bytes=1024,
        )
    assert direct.value.code == "egress_failed"
    assert direct.value.__context__ is None
    assert direct.value.__cause__ is None
    assert "custom callback detail" not in str(direct.value)
    assert "custom callback detail" not in "".join(
        traceback.format_exception(direct.value)
    )
    _assert_no_bearer_in_traceback(direct.value)
