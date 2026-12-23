from types import SimpleNamespace

import pytest
from batten.capabilities import EgressBinding, HostCapabilities, SecretsBinding
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.network.egress import Caps, EgressError, RawResponse, parse_connections
from batten.secrets import SecretsError
from batten.secrets.cloudflare import CloudflareSecretSource

TOKEN = "fabricated-wired-token"
BINDING_NAME = "CRM_SECRET"
SETTINGS = {
    "secrets": [{"purpose": "crm-api", "description": "CRM token"}],
    "connections": [
        {
            "id": "crm",
            "host": "api.example.com",
            "methods": ["GET", "POST"],
            "auth": {"secret": {"purpose": "crm-api"}},
        }
    ],
}


HOSTS = Caps(
    approved_hosts=frozenset({"api.example.com"}),
    secret_hosts={"crm-api": frozenset({"api.example.com"})},
)


class Gate:
    def __init__(self):
        self.live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, invocation, status, mutation))


class Transport:
    def __init__(self):
        self.calls = []

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return RawResponse(200, {}, b"ok")


def scope():
    return ExecutionScope(
        ArtifactRef("app", "digest"), Actor("alice"), "req-1", 10**9, "lease"
    )


def build(settings=SETTINGS, secrets=True, egress=True):
    gate, capture, transport = Gate(), Capture(), Transport()
    source = CloudflareSecretSource(SimpleNamespace(**{BINDING_NAME: TOKEN}))
    caps = HostCapabilities(
        gate,
        capture,
        settings,
        secrets=SecretsBinding({"crm-api": BINDING_NAME}, source) if secrets else None,
        egress=EgressBinding(transport, HOSTS) if egress else None,
    )
    return caps, gate, capture, transport


async def test_secret_and_call_run_in_scope_and_audit_without_values():
    caps, _, capture, transport = build()
    context = caps.context(scope())
    reply = await context.egress().connection("crm").request("POST", "/x", json={})
    assert reply.status == 200
    assert transport.calls[0]["headers"]["Authorization"] == "Bearer " + TOKEN
    assert capture.frames == [
        ("alice", "secret:crm-api", "req-1", "resolved", False),
        ("alice", "egress:crm", "req-1", "POST started", True),
        ("alice", "egress:crm", "req-1", "POST 200", True),
    ]
    assert TOKEN not in repr(capture.frames)
    assert BINDING_NAME not in repr(capture.frames)


async def test_closed_scope_is_refused_before_any_effect():
    caps, gate, capture, transport = build()
    context = caps.context(scope())
    gate.live = False
    with pytest.raises(SecretsError, match="permission_denied"):
        await context.secrets().resolve("crm-api")
    with pytest.raises(EgressError, match="permission_denied"):
        await context.egress().connection("crm").request("GET", "/x")
    assert transport.calls == []
    assert [frame[3] for frame in capture.frames] == [
        "permission_denied",
        "GET permission_denied",
    ]


def test_admission_refuses_what_the_binding_cannot_satisfy():
    with pytest.raises(SecretsError, match="capability_unavailable"):
        build(secrets=False)
    with pytest.raises(EgressError, match="capability_unavailable"):
        build(egress=False)
    with pytest.raises(ValueError, match="unknown capability setting"):
        build({"teleport": []})
    with pytest.raises(EgressError, match="invalid_requirement"):
        build({"connections": [{"id": "a", "host": "1.2.3.4", "methods": ["GET"]}]})


async def test_no_declarations_means_nothing_is_reachable():
    caps, *_ = build({}, secrets=False, egress=False)
    context = caps.context(scope())
    with pytest.raises(SecretsError, match="unknown_secret_purpose"):
        await context.secrets().resolve("crm-api")
    with pytest.raises(EgressError, match="unknown_connection"):
        context.egress().connection("crm")
    assert parse_connections([]) == ()


async def test_egress_audit_never_records_rejected_method_text():
    from batten.capabilities._authority import EgressAudit

    caps, _, capture, transport = build()
    context = caps.context(scope())
    with pytest.raises(EgressError, match="method_not_allowed"):
        await context.egress().connection("crm").request("BAD /secret?tok=1\r\n", "/x")
    assert transport.calls == []
    assert capture.frames == [
        ("alice", "egress:crm", "req-1", "- method_not_allowed", False)
    ]
    assert "BAD" not in repr(capture.frames) and "secret" not in repr(capture.frames)

    direct_capture = Capture()
    await EgressAudit(scope(), direct_capture).observe(
        "crm", "BAD /secret\r\n", "method_not_allowed", 0
    )
    assert direct_capture.frames == [
        ("alice", "egress:crm", "req-1", "- method_not_allowed", False)
    ]


async def test_secret_audit_records_undeclared_purpose_without_verbatim_text():
    from batten.capabilities._authority import SecretsAuthority

    caps, gate, capture, _ = build()
    context = caps.context(scope())
    with pytest.raises(SecretsError, match="unknown_secret_purpose"):
        await context.secrets().resolve("other")
    with pytest.raises(SecretsError, match="unknown_secret_purpose"):
        await context.secrets().resolve("BAD /secret/value\r\n")
    assert capture.frames == [
        ("alice", "secret:other", "req-1", "unknown_secret_purpose", False),
        ("alice", "secret:-", "req-1", "unknown_secret_purpose", False),
    ]
    assert "BAD" not in repr(capture.frames)
    assert "secret/value" not in repr(capture.frames)

    direct_capture = Capture()
    await SecretsAuthority(gate, scope(), direct_capture).observe(
        "BAD /secret\r\n", "unknown_secret_purpose"
    )
    assert direct_capture.frames == [
        ("alice", "secret:-", "req-1", "unknown_secret_purpose", False)
    ]
