"""A local SMTP sink for tests: STARTTLS or implicit TLS, AUTH, scripted replies.

Key material is made at test time by a throwaway CA (`trustme`); none is checked in."""

from __future__ import annotations

import asyncio
import socket
import ssl
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

import trustme
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, AuthResult, Envelope, Session


@dataclass
class Sink:
    host: str = "127.0.0.1"
    port: int = 0
    mails: list[Envelope] = field(default_factory=list)
    refuse: set[str] = field(default_factory=set)  # recipients answered 550
    data_reply: str | None = None  # a reply code line for DATA, such as "451 try later"
    stall_seconds: float = 0.0
    login: tuple[str, str] = ("relay-user", "relay-pass")
    ca: trustme.CA = field(default_factory=trustme.CA)

    def trusting(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        self.ca.configure_trust(context)
        return context


class _Handler:
    def __init__(self, sink: Sink) -> None:
        self.sink = sink

    async def handle_RCPT(
        self, server: SMTP, session: Session, envelope: Envelope, address: str, options
    ) -> str:
        if self.sink.stall_seconds:
            await asyncio.sleep(self.sink.stall_seconds)
        if address in self.sink.refuse:
            return "550 5.1.1 no such mailbox"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(
        self, server: SMTP, session: Session, envelope: Envelope
    ) -> str:
        if self.sink.data_reply is not None:
            return self.sink.data_reply
        self.sink.mails.append(envelope)
        return "250 OK"


def _free_port(host: str) -> int:
    with socket.socket() as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


@contextmanager
def running(
    sink: Sink, *, implicit: bool = False, auth: bool = True
) -> Generator[Sink]:
    sink.port = _free_port(sink.host)
    cert = sink.ca.issue_cert("127.0.0.1", "localhost")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    cert.configure_cert(server)

    def authenticate(srv, session, envelope, mechanism, data) -> AuthResult:
        ok = (data.login, data.password) == tuple(x.encode() for x in sink.login)
        return AuthResult(success=ok)

    controller = Controller(
        _Handler(sink),
        hostname=sink.host,
        port=sink.port,
        ssl_context=server if implicit else None,
        tls_context=None if implicit else server,
        require_starttls=not implicit,
        authenticator=authenticate if auth else None,
        auth_required=False,
        auth_require_tls=True,
    )
    controller.start()
    try:
        yield sink
    finally:
        controller.stop()
