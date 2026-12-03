"""Email over SMTP with the standard library. The host supplies the credential."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
import uuid
from email.message import EmailMessage

from batten.notify import Message, NotifyError

__all__ = ["SmtpBackend"]


class SmtpBackend:
    """Sends through one relay with STARTTLS; the sender and credential are operator-owned."""

    def __init__(
        self,
        host: str,
        port: int,
        sender: str,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._host, self._port, self._sender = host, port, sender
        self._login = (username, password)
        self._timeout = timeout

    def _send(self, message: Message) -> str:
        mail = EmailMessage()
        mail["From"], mail["To"], mail["Subject"] = (
            self._sender,
            message.address,
            message.subject,
        )
        mail["Message-ID"] = f"<{uuid.uuid4().hex}@{self._host}>"
        mail.set_content(message.body)
        with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as relay:
            relay.starttls(context=ssl.create_default_context())
            username, password = self._login
            if username is not None and password is not None:
                relay.login(username, password)
            relay.send_message(mail)
        return str(mail["Message-ID"])

    async def deliver(self, message: Message) -> str:
        if message.kind != "email":
            raise NotifyError("unavailable", message.channel)
        try:
            return await asyncio.to_thread(self._send, message)
        except (smtplib.SMTPException, OSError, ValueError):
            raise NotifyError("unavailable", message.channel) from None
