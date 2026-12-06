import ssl
import time
from typing import Any

import pytest
import trustme
from batten.notify import Message, NotifyError
from batten.notify.smtp import SmtpBackend
from smtp_sink import Sink, running

SENDER = "noreply@mail.example.test"
TO = "sam@example.test"


def backend(sink: Sink, **options: Any) -> SmtpBackend:
    options.setdefault("context", sink.trusting())
    options.setdefault("timeout", 3.0)
    return SmtpBackend(sink.host, sink.port, SENDER, **options)


def email(
    address: str = TO, subject: str = "Hi Sam", body: str = "Body text"
) -> Message:
    return Message("mail", "email", address, subject, body)


async def test_delivers_with_the_right_envelope_headers_and_body():
    with running(Sink()) as sink:
        provider_id = await backend(
            sink, username="relay-user", password="relay-pass"
        ).deliver(email())
    (mail,) = sink.mails
    assert mail.mail_from == SENDER and mail.rcpt_tos == [TO]
    content = mail.content
    text = content.decode() if isinstance(content, bytes) else str(content)
    assert (
        f"From: {SENDER}" in text and f"To: {TO}" in text and "Subject: Hi Sam" in text
    )
    assert "Bcc" not in text and "Body text" in text
    assert provider_id.endswith("@mail.example.test>")
    assert f"Message-ID: {provider_id}" in text


async def test_implicit_tls():
    with running(Sink(), implicit=True) as sink:
        await backend(sink, tls="implicit").deliver(email())
    assert len(sink.mails) == 1


@pytest.mark.parametrize(
    "address",
    [
        "a@example.test,b@example.test",
        "a@example.test\r\nBcc: b@example.test",
        "<a@example.test>",
        "a b@example.test",
        "a@example.test;b@example.test",
        "no-at-sign",
        '"a"@example.test',
        "",
    ],
)
async def test_an_address_that_could_reach_several_recipients_is_refused_before_connecting(
    address,
):
    sink = Sink(port=1)  # nothing listens: a connection attempt would be `unavailable`
    with pytest.raises(NotifyError, match="recipient_refused"):
        await backend(sink).deliver(email(address))


async def test_a_permanent_per_address_refusal_is_recipient_refused():
    with running(Sink(refuse={TO})) as sink, pytest.raises(NotifyError) as error:
        await backend(sink).deliver(email())
    assert error.value.code == "recipient_refused" and sink.mails == []


async def test_a_temporary_failure_is_unavailable():
    with running(Sink(data_reply="451 try later")) as sink:
        with pytest.raises(NotifyError, match="unavailable"):
            await backend(sink).deliver(email())


async def test_a_refused_connection_is_unavailable():
    with running(Sink()) as sink:
        port = sink.port
    with pytest.raises(NotifyError, match="unavailable"):
        await SmtpBackend("127.0.0.1", port, SENDER, timeout=1.0).deliver(email())


async def test_bad_credentials_are_unavailable():
    with running(Sink()) as sink:
        with pytest.raises(NotifyError, match="unavailable"):
            await backend(sink, username="relay-user", password="wrong").deliver(
                email()
            )
    assert sink.mails == []


async def test_an_untrusted_certificate_authority_is_unavailable():
    with running(Sink()) as sink:
        other = ssl.create_default_context()
        trustme.CA().configure_trust(other)
        with pytest.raises(NotifyError, match="unavailable"):
            await backend(sink, context=other).deliver(email())
    assert sink.mails == []


async def test_a_stalled_relay_hits_the_timeout():
    with running(Sink(stall_seconds=3.0)) as sink:
        started = time.monotonic()
        with pytest.raises(NotifyError, match="unavailable"):
            await backend(sink, timeout=0.3).deliver(email())
    assert time.monotonic() - started < 2.5


async def test_only_email_is_sent_and_the_repr_hides_credentials():
    sink = Sink(port=1)
    with pytest.raises(NotifyError, match="unavailable"):
        await backend(sink).deliver(Message("c", "chat", "x", "s", "b"))
    assert "pass" not in repr(backend(sink, password="pass-marker", username="u"))


def test_bad_construction_is_refused():
    options: dict[str, Any] = {"tls": "plain"}
    with pytest.raises(ValueError):
        SmtpBackend("h", 25, SENDER, **options)
    for timeout in (16.0, 0):
        with pytest.raises(ValueError):
            SmtpBackend("h", 25, SENDER, timeout=timeout)
    with pytest.raises(ValueError):
        SmtpBackend("h", 25, "a@x.test, b@x.test")
