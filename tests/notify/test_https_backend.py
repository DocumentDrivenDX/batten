import json
from typing import Any

import pytest
from batten.network.egress import EgressError, RawResponse
from batten.notify import Message, NotifyError
from batten.notify.https import HttpsBackend, HttpsBackendConfig

SECRET = "secret-marker-9f3"
REQUEST = {
    "From": "$sender",
    "To": "$to",
    "Subject": "$subject",
    "TextBody": "$body",
    "n": 1,
}


class Recording:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    async def send(self, **call):
        self.calls.append(call)
        reply = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(reply, Exception):
            raise reply
        return reply


def ok(body=b"{}", status=200, truncated=False):
    return RawResponse(status, {}, body, truncated)


def config(**changes: Any) -> HttpsBackendConfig:
    base: dict[str, Any] = dict(
        host="api.mail.example.test",
        target="/v1/send?x=1",
        request=REQUEST,
        sender="noreply@example.test",
    )
    return HttpsBackendConfig(**{**base, **changes})


async def key():
    return SECRET


def message(**changes: Any) -> Message:
    base: dict[str, Any] = dict(
        channel="mail",
        kind="email",
        address="sam@example.test",
        subject="Hi",
        body="Body",
        idempotency="ab" * 32,
    )
    return Message(**{**base, **changes})


async def test_builds_the_request_and_sets_the_credential_only_in_its_header():
    transport = Recording(ok(b'{"id": "m-1"}'))
    backend = HttpsBackend(
        transport, key, config(idempotency_header="Idempotency-Key", id_path="id")
    )
    assert await backend.deliver(message()) == "m-1"
    (call,) = transport.calls
    assert (call["host"], call["method"], call["target"]) == (
        "api.mail.example.test",
        "POST",
        "/v1/send?x=1",
    )
    assert json.loads(call["body"]) == {
        "From": "noreply@example.test",
        "To": "sam@example.test",
        "Subject": "Hi",
        "TextBody": "Body",
        "n": 1,
    }
    assert call["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert call["headers"]["Idempotency-Key"] == "ab" * 32
    assert SECRET not in call["body"].decode() and call["max_bytes"] == 65_536
    assert SECRET not in repr(backend) and SECRET not in repr(config())


async def test_text_is_escaped_for_the_service_that_renders_it():
    nasty = "<!channel> <a href=x>&'\""
    for fmt, expect in (
        ("plain", nasty),
        ("chat", "&lt;!channel&gt; &lt;a href=x&gt;&amp;'\""),
        ("html", "&lt;!channel&gt; &lt;a href=x&gt;&amp;&#x27;&quot;"),
    ):
        transport = Recording(ok())
        await HttpsBackend(transport, key, config(format=fmt)).deliver(
            message(subject=nasty, body=nasty)
        )
        sent = json.loads(transport.calls[0]["body"])
        assert sent["Subject"] == expect and sent["TextBody"] == expect
    with pytest.raises(ValueError):
        config(format="markdown")


async def test_a_bare_header_value_and_no_credential():
    transport = Recording(ok())
    await HttpsBackend(
        transport, key, config(credential_header="X-Api-Key", credential_scheme=None)
    ).deliver(message())
    assert transport.calls[0]["headers"]["X-Api-Key"] == SECRET
    transport = Recording(ok())
    await HttpsBackend(transport, None, config(credential_header=None)).deliver(
        message()
    )
    assert set(transport.calls[0]["headers"]) == {"Content-Type"}


async def test_values_cannot_change_the_json_structure():
    nasty = '", "Bcc": "x@y.test"} ${to} $sender {{ \\'
    transport = Recording(ok())
    await HttpsBackend(transport, key, config()).deliver(
        message(subject=nasty, body=nasty)
    )
    sent = json.loads(transport.calls[0]["body"])
    assert (
        set(sent) == set(REQUEST)
        and sent["Subject"] == nasty
        and sent["TextBody"] == nasty
    )


@pytest.mark.parametrize(
    "changes",
    [
        dict(host="203.0.113.7"),
        dict(host="api.example.test:8443"),
        dict(host="Example.test"),
        dict(target="/a/$to"),
        dict(target="//evil"),
        dict(target="v1"),
        dict(request={"x": "$other"}),
        dict(request={"x": object()}),
        dict(request={"x": "$"}),
        dict(timeout_ms=0),
        dict(timeout_ms=30_001),
        dict(credential_header="Bad Header"),
        dict(credential_header="Content-Type"),
        dict(sender=""),
    ],
)
def test_bad_settings_are_refused(changes):
    with pytest.raises(ValueError):
        config(**changes)


def test_a_key_and_a_header_come_together():
    with pytest.raises(ValueError):
        HttpsBackend(Recording(ok()), None, config())
    with pytest.raises(ValueError):
        HttpsBackend(Recording(ok()), key, config(credential_header=None))


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (ok(status=429), "backpressure"),
        (ok(status=422), "recipient_refused"),
        (ok(status=500), "unavailable"),
        (ok(status=302), "unavailable"),
        (ok(truncated=True), "unavailable"),
        (EgressError("unavailable"), "unavailable"),
    ],
)
async def test_status_mapping(reply, code):
    backend = HttpsBackend(
        Recording(reply), key, config(refused_statuses=frozenset({422}))
    )
    with pytest.raises(NotifyError) as error:
        await backend.deliver(message())
    assert error.value.code == code


async def test_success_json_and_id_path():
    backend = HttpsBackend(
        Recording(
            ok(b'{"ok": false}'), ok(b"not json"), ok(b'{"ok": true, "r": {"id": 7}}')
        ),
        key,
        config(success_json=("ok", True), id_path="r.id"),
    )
    for _ in range(2):
        with pytest.raises(NotifyError, match="unavailable"):
            await backend.deliver(message())
    assert await backend.deliver(message()) == "7"


async def test_without_an_id_the_receipt_id_is_derived_not_the_raw_key():
    assert (
        await HttpsBackend(Recording(ok(b"")), key, config()).deliver(message())
        == "https-" + "ab" * 8
    )


async def test_oversize_request_and_bad_address_never_reach_the_transport():
    transport = Recording(ok())
    backend = HttpsBackend(transport, key, config())
    with pytest.raises(NotifyError, match="invalid_request"):
        await backend.deliver(message(body="x" * 300_000))
    with pytest.raises(NotifyError, match="recipient_refused"):
        await backend.deliver(message(address="a@x.test,b@x.test"))
    assert transport.calls == []


async def test_a_chat_address_is_not_an_email_address():
    transport = Recording(ok(b'{"ok": true}'))
    chat = config(
        request={"channel": "$to", "text": "$body"}, success_json=("ok", True)
    )
    await HttpsBackend(transport, key, chat).deliver(
        message(kind="chat", address="C0123")
    )
    assert json.loads(transport.calls[0]["body"]) == {
        "channel": "C0123",
        "text": "Body",
    }


async def test_a_failing_key_is_unavailable_without_its_text():
    async def broken():
        raise RuntimeError(SECRET)

    with pytest.raises(NotifyError) as error:
        await HttpsBackend(Recording(ok()), broken, config()).deliver(message())
    assert error.value.code == "unavailable" and SECRET not in repr(
        error.value.__cause__
    )
