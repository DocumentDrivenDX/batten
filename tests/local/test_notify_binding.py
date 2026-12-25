import json

import pytest
from batten.capabilities import (
    HostCapabilities,
    PermissionBindingConfig,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.hosting.databricks._notify import RosterDirectory, notify_binding
from batten.hosting.local import load_profile
from batten.network.egress import RawResponse
from batten.notify import Limits, NotifyError
from batten.notify.https import HttpsBackend
from batten.notify.memory import MemorySendLedger
from batten.notify.smtp import SmtpBackend
from batten.permissions import Approver, Ledger, MemoryStore, Policy

SECRET_VALUE = "fabricated-secret-marker"
HTTPS = {
    "kind": "https",
    "host": "api.mail.example.test",
    "target": "/v1/send",
    "request": {
        "From": "$sender",
        "To": "$to",
        "Subject": "$subject",
        "TextBody": "$body",
    },
    "sender": "noreply@example.test",
    "credential": {"secret": "mail-key"},
}
TEMPLATES = {"welcome": {"subject": "Hi $name", "body": "Hello $name"}}


def channel(**changes):
    return {"backend": HTTPS, "templates": TEMPLATES, **changes}


def write(tmp_path, data):
    path = tmp_path / "p.json"
    path.write_text(json.dumps(data))
    return path


class Transport:
    def __init__(self):
        self.calls = []

    async def send(self, **call):
        self.calls.append(call)
        return RawResponse(200, {}, b"{}")


class Secrets:
    def __init__(self, values):
        self.values = values

    async def read(self, key):
        return self.values.get(key)


class Durable(MemorySendLedger):
    durable = True


def profile(tmp_path, notify, purposes=None):
    secrets = tmp_path / "run"
    secrets.mkdir(exist_ok=True)
    (secrets / "mail-secret").write_text(SECRET_VALUE)
    return load_profile([
        write(
            tmp_path,
            {
                "secrets": {
                    "directory": str(secrets),
                    "purposes": purposes or {"mail-key": "mail-secret"},
                },
                "notify": notify,
            },
        )
    ])


async def test_a_local_profile_binds_https_and_smtp_channels(tmp_path):
    smtp = {
        "kind": "smtp",
        "host": "relay.example.test",
        "port": 587,
        "sender": "n@example.test",
        "timeout": 5,
    }
    loaded = profile(
        tmp_path,
        {
            "channels": {
                "mail": channel(
                    limits={"per_recipient": 3, "daily": 50}, recipients=["sam"]
                ),
                "relay": {"backend": smtp, "templates": TEMPLATES, "lease_seconds": 60},
            },
            "directory": {"sam": {"email": "sam@example.test", "chat": "C1"}},
        },
    )
    binding = loaded.notify
    assert binding is not None
    mail, relay = binding.channels["mail"], binding.channels["relay"]
    assert isinstance(mail.backend, HttpsBackend) and isinstance(
        relay.backend, SmtpBackend
    )
    assert mail.limits == Limits(100, 60.0, 3, 50) and mail.recipients == frozenset({
        "sam"
    })
    assert relay.lease_seconds == 60 and relay.recipients is None
    assert await binding.directory.address("sam", "email") == "sam@example.test"
    assert await binding.directory.address("sam", "chat") == "C1"
    assert SECRET_VALUE not in repr(binding)


async def test_a_profile_without_notify_has_none(tmp_path):
    assert load_profile([write(tmp_path, {})]).notify is None


@pytest.mark.parametrize(
    ("notify", "named"),
    [
        ({"bogus": 1}, "notify.bogus"),
        ({"channels": {"m": channel(extra=1)}}, "channels.m.extra"),
        (
            {"channels": {"m": channel(limits={"hourly": 1})}},
            "channels.m.limits.hourly",
        ),
        ({"channels": {"m": channel(limits={"sends": 0})}}, "channels.m.limits"),
        ({"channels": {"m": channel(lease_seconds=5)}}, "channels.m.lease_seconds"),
        (
            {
                "channels": {
                    "m": channel(backend={**HTTPS, "credential": {"secret": "unknown"}})
                }
            },
            "channels.m.backend.credential.secret",
        ),
        (
            {"channels": {"m": channel(backend={**HTTPS, "host": "203.0.113.5"})}},
            "channels.m.backend",
        ),
        (
            {
                "channels": {
                    "m": channel(backend={**HTTPS, "password": "inline-secret-value"})
                }
            },
            "channels.m.backend.password",
        ),
        (
            {"channels": {"m": channel(backend={"kind": "pigeon"})}},
            "channels.m.backend.kind",
        ),
        ({"channels": {"m": channel(recipients="sam")}}, "channels.m.recipients"),
        ({"directory": {"sam": {"phone": "1"}}}, "notify.directory.phone"),
    ],
)
def test_a_bad_notify_section_names_the_setting_never_a_value(tmp_path, notify, named):
    with pytest.raises(ValueError) as error:
        profile(tmp_path, notify)
    assert named in str(error.value) and "inline-secret-value" not in str(error.value)
    assert "203.0.113.5" not in str(error.value)


ROSTER = {
    "user:sam@example.test": {"id": "1@2", "email": "sam@example.test"},
    "user:odd@example.test": {"id": "3@4", "email": "a@example.test,b@example.test"},
    "service-principal:abcdef12": {"id": "abcdef12", "email": ""},
}


async def test_the_roster_directory_addresses_people_with_a_valid_email_only():
    directory = RosterDirectory(ROSTER, {"user:sam@example.test": "C42"})
    assert (
        await directory.address("user:sam@example.test", "email") == "sam@example.test"
    )
    assert await directory.address("user:sam@example.test", "chat") == "C42"
    for who in (
        "service-principal:abcdef12",
        "user:odd@example.test",
        "user:ghost@example.test",
    ):
        assert await directory.address(who, "email") is None
    assert await directory.address("user:odd@example.test", "chat") is None


async def build(settings=None, ledger=None, secrets=None, **changes):
    return await notify_binding(
        settings or {"channels": {"mail": channel()}},
        ledger=ledger or Durable(),
        secrets=secrets or Secrets({"mail-key": SECRET_VALUE}),
        transport=Transport(),
        roster=ROSTER,
        **changes,
    )


async def test_the_databricks_binding_applies_the_tighter_defaults_and_sends():
    binding = await build()
    mail = binding.channels["mail"]
    assert mail.limits == Limits(60, 60, 5, 2000)
    assert isinstance(mail.backend, HttpsBackend)
    assert (
        await binding.directory.address("user:sam@example.test", "email")
        == "sam@example.test"
    )


async def test_a_memory_ledger_is_refused_on_databricks():
    with pytest.raises(ValueError, match="durable"):
        await build(ledger=MemorySendLedger())


@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({"channels": {"m": channel(lease_seconds=10)}}, "channels.m.lease_seconds"),
        ({"channels": {"m": channel(limits={"daily": 0})}}, "channels.m.limits"),
        (
            {"channels": {"m": channel(backend={**HTTPS, "timeout_ms": 0})}},
            "channels.m.backend",
        ),
        ({"channels": {"m": channel()}, "other": 1}, "other"),
        ({"channels": {"m": channel()}, "chat_ids": {"sam": 1}}, "chat_ids"),
    ],
)
async def test_each_bad_setting_is_refused_by_name(settings, named):
    with pytest.raises(ValueError, match=named.replace(".", r"\.")):
        await build(settings)


async def test_an_unreadable_credential_secret_is_refused_at_startup_without_its_value():
    with pytest.raises(ValueError) as error:
        await build(secrets=Secrets({}))
    assert "channels.mail.backend.credential.secret" in str(error.value)


class Gate:
    def scope_active(self, scope):
        return True


class Capture:
    def __init__(self):
        self.reads = []

    async def capture(self, actor, operation, invocation, status, mutation):
        if operation.startswith("secret:"):
            self.reads.append((actor.subject, operation, invocation, status))


async def test_a_send_records_the_credential_read_and_a_refused_send_has_none():
    sam = "user:sam@example.test"
    settings = {"channels": [{"id": "mail", "kind": "email", "templates": ["welcome"]}]}
    ops = Approver("ops", frozenset({"operator"}))
    ledger = Ledger(MemoryStore(), Policy())
    (asked,) = await ledger.submit(
        "app", "r1", "1" * 64, permission_drafts(settings), requested_by="author"
    )
    await ledger.decide(asked.id, "approve", ops, decision_id="d", expected_version=1)
    capture = Capture()
    capabilities = HostCapabilities(
        Gate(),
        capture,
        settings,
        notify=await build(),
        permissions=PermissionBindingConfig(
            ledger, "app", "r1", await ledger.grants("app", "r1")
        ),
    )

    async def send(invocation):
        scope = ExecutionScope(
            ArtifactRef("app", "d"), Actor(sam), invocation, 10**9, "l"
        )
        mail = capabilities.context(scope).notify().channel("mail")
        await mail.send(sam, "welcome", {"name": "Sam"}, key=invocation)

    await send("req-1")
    read = (sam, "secret:credential:host:notify:mail", "req-1", "resolved")
    assert capture.reads == [read]

    (grant,) = [i.grant for i in await ledger.listing("app") if i.grant]
    await ledger.revoke(grant, "stopped", ops)
    with pytest.raises(NotifyError, match="permission_denied"):
        await send("req-2")
    assert capture.reads == [read]
