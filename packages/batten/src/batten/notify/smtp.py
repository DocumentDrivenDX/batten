"""Email over SMTP with the standard library. The host supplies the credential."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
import uuid
from collections.abc import Awaitable, Callable
from email.message import EmailMessage
from typing import Literal

from batten.notify import Message, NotifyError, valid_address

__all__ = ["SmtpBackend"]

MAX_TIMEOUT = 15.0


class SmtpBackend:
    """Sends through one relay; the sender and credential are operator-owned.

    `tls="starttls"` upgrades a plain connection, `"implicit"` connects over TLS. `context`
    decides what is trusted and defaults to the system's verified context; an unverified
    context is never the default. `timeout` (seconds, at most 15) applies to each socket
    operation, so a send ends within about six times that. `credentials`, when given, is
    awaited for `(username, password)` at each send, so the host can back it with
    `batten.secrets`; it takes the place of `username` and `password`."""

    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
        tls: Literal["starttls", "implicit"] = "starttls",
        context: ssl.SSLContext | None = None,
        credentials: Callable[[], Awaitable[tuple[str, str] | None]] | None = None,
    ) -> None:
        if tls not in ("starttls", "implicit"):
            raise ValueError("tls must be starttls or implicit")
        if not valid_address(sender):
            raise ValueError("sender must be one address")
        if not 0 < timeout <= MAX_TIMEOUT:
            raise ValueError(f"timeout must be above 0 and at most {MAX_TIMEOUT:g}")
        self._host, self._port, self._sender = host, port, sender
        self._login = (username, password)
        self._timeout, self._tls, self._context = timeout, tls, context
        self._credentials = credentials

    def __repr__(self) -> str:
        return f"SmtpBackend(host={self._host!r})"

    def _connect(self, context: ssl.SSLContext) -> smtplib.SMTP:
        if self._tls == "implicit":
            return smtplib.SMTP_SSL(
                self._host, self._port, timeout=self._timeout, context=context
            )
        relay = smtplib.SMTP(self._host, self._port, timeout=self._timeout)
        try:
            relay.starttls(context=context)
        except BaseException:
            relay.close()
            raise
        return relay

    def _send(self, message: Message, login: tuple[str | None, str | None]) -> str:
        mail = EmailMessage()
        mail["From"], mail["To"], mail["Subject"] = (
            self._sender,
            message.address,
            message.subject,
        )
        domain = self._sender.rpartition("@")[2]
        mail["Message-ID"] = f"<{uuid.uuid4().hex}@{domain}>"
        mail.set_content(message.body)
        context = self._context or ssl.create_default_context()
        with self._connect(context) as relay:
            username, password = login
            if username is not None and password is not None:
                relay.login(username, password)
            relay.send_message(mail, from_addr=self._sender, to_addrs=[message.address])
        return str(mail["Message-ID"])

    async def deliver(self, message: Message) -> str:
        if message.kind != "email":
            raise NotifyError("unavailable", message.channel)
        if not valid_address(message.address):
            raise NotifyError("recipient_refused", message.channel)
        try:
            login = self._login
            if self._credentials is not None:
                login = await self._credentials() or (None, None)
            return await asyncio.to_thread(self._send, message, login)
        except smtplib.SMTPRecipientsRefused:
            raise NotifyError("recipient_refused", message.channel) from None
        except Exception:
            raise NotifyError("unavailable", message.channel) from None
