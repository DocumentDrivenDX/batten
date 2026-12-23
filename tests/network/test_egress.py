import traceback

import pytest
from batten.network.egress import (
    Caps,
    EgressError,
    RawResponse,
    create_egress,
    parse_connections,
)
from batten.secrets import create_secrets, parse_requirements

TOKEN = "fabricated-egress-token"


class Fake:
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply or RawResponse(200, {"X": "1"}, b"ok")

    async def send(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


class Source:
    async def read(self, key):
        return TOKEN


class Audit:
    def __init__(self):
        self.events = []

    async def observe(self, connection, method, status, duration_ms):
        self.events.append((connection, method, status))


def spec(**over):
    item = {"id": "crm", "host": "api.example.com", "methods": ["GET", "POST"]}
    item.update(over)
    return parse_connections([item])


HOSTS = frozenset({"api.example.com"})
OPEN = Caps(approved_hosts=HOSTS, secret_hosts={"crm-api": HOSTS})


def make(transport, specs=None, **kw):
    kw.setdefault("caps", OPEN)
    return create_egress(specs or spec(), transport, **kw).connection("crm")


async def test_get_sends_to_declared_host_only_with_path_and_query():
    fake = Fake()
    reply = await make(fake).request("GET", "/v1/items", query={"q": "a b"})
    assert (reply.status, reply.body) == (200, b"ok")
    call = fake.calls[0]
    assert call["host"] == "api.example.com"
    assert call["target"] == "/v1/items?q=a+b"


@pytest.mark.parametrize(
    "path",
    [
        "//evil.example.com/x",
        "http://evil.example.com/",
        "v1",
        "/a b",
        "/x\r\nHost: y",
        "/a#f",
        "/a?b",
    ],
)
async def test_path_cannot_change_the_destination(path):
    fake = Fake()
    with pytest.raises(EgressError, match="invalid_request"):
        await make(fake).request("GET", path)
    assert fake.calls == []


async def test_undeclared_method_and_connection():
    fake = Fake()
    with pytest.raises(EgressError, match="method_not_allowed"):
        await make(fake).request("DELETE", "/x")
    with pytest.raises(EgressError, match="unknown_connection"):
        create_egress(spec(), fake, OPEN).connection("other")
    assert fake.calls == []


@pytest.mark.parametrize(
    "header", ["Authorization", "cookie", "Host", "Content-Length"]
)
async def test_caller_cannot_set_credential_or_framing_headers(header):
    fake = Fake()
    with pytest.raises(EgressError, match="invalid_request"):
        await make(fake).request("GET", "/x", headers={header: "x"})
    with pytest.raises(EgressError, match="invalid_request"):
        await make(fake).request("GET", "/x", headers={"X-A": "a\r\nB: c"})
    assert fake.calls == []


async def test_host_adds_bearer_credential_and_audit_omits_it():
    secrets = create_secrets(
        parse_requirements([{"purpose": "crm-api", "description": "t"}]),
        {"crm-api": "k"},
        Source(),
    )
    audit, fake = Audit(), Fake()
    conn = make(
        fake,
        spec(auth={"secret": {"purpose": "crm-api"}}),
        secrets=secrets,
        authority=audit,
    )
    await conn.request("POST", "/x", json={"a": 1})
    call = fake.calls[0]
    assert call["headers"]["Authorization"] == "Bearer " + TOKEN
    assert call["body"] == b'{"a": 1}'
    assert audit.events == [("crm", "POST", "started"), ("crm", "POST", 200)]
    assert TOKEN not in repr(audit.events)


def test_auth_requires_secrets_and_host_may_refuse_a_host():
    auth = {"secret": {"purpose": "crm-api"}}
    with pytest.raises(EgressError, match="capability_unavailable"):
        create_egress(spec(auth=auth), Fake(), OPEN)
    with pytest.raises(EgressError, match="capability_unavailable"):
        create_egress(
            spec(), Fake(), Caps(approved_hosts=frozenset({"other.example.com"}))
        )


def test_nothing_is_reachable_until_the_operator_approves_the_host():
    with pytest.raises(EgressError, match="capability_unavailable"):
        create_egress(spec(), Fake())
    with pytest.raises(EgressError, match="capability_unavailable"):
        create_egress(spec(), Fake(), Caps())
    create_egress(spec(), Fake(), Caps(approved_hosts=HOSTS))


def test_a_secret_goes_only_to_hosts_the_operator_pairs_with_it():
    auth = {"secret": {"purpose": "crm-api"}}
    secrets = create_secrets(
        parse_requirements([{"purpose": "crm-api", "description": "t"}]),
        {"crm-api": "k"},
        Source(),
    )
    approved = Caps(approved_hosts=HOSTS)
    with pytest.raises(
        EgressError, match="capability_unavailable"
    ):  # host ok, not paired
        create_egress(spec(auth=auth), Fake(), approved, secrets=secrets)
    elsewhere = Caps(
        approved_hosts=HOSTS, secret_hosts={"crm-api": frozenset({"other.example.com"})}
    )
    with pytest.raises(
        EgressError, match="capability_unavailable"
    ):  # paired to another host
        create_egress(spec(auth=auth), Fake(), elsewhere, secrets=secrets)
    evil = spec(host="evil.example.com", auth=auth)
    both = Caps(
        approved_hosts=HOSTS | {"evil.example.com"}, secret_hosts={"crm-api": HOSTS}
    )
    with pytest.raises(EgressError, match="capability_unavailable"):  # the attack
        create_egress(evil, Fake(), both, secrets=secrets)
    create_egress(spec(auth=auth), Fake(), OPEN, secrets=secrets)


async def test_unavailable_secret_is_an_egress_failure_without_a_request():
    class Missing:
        async def read(self, key):
            return None

    secrets = create_secrets(
        parse_requirements([{"purpose": "crm-api", "description": "t"}]),
        {"crm-api": "k"},
        Missing(),
    )
    fake = Fake()
    conn = make(fake, spec(auth={"secret": {"purpose": "crm-api"}}), secrets=secrets)
    with pytest.raises(EgressError, match="egress_failed"):
        await conn.request("GET", "/x")
    assert fake.calls == []


@pytest.mark.parametrize(
    ("location", "refused"),
    [
        ("https://evil.example.com/x", True),
        ("//evil.example.com/x", True),
        ("http://api.example.com/x", True),
        ("https://api.example.com/next", False),
        ("https://api.example.com:443/next", False),
        ("https://API.EXAMPLE.COM:443/next", False),
        ("https://api.example.com:8443/next", True),
        ("https://api.example.com:80/next", True),
        ("https://api.example.com:0/next", True),
        ("https://api.example.com:notaport/next", True),
        ("https://api.example.com:99999/next", True),
        ("https://[api.example.com]/next", True),
        ("https://user@api.example.com/next", True),
        ("https://user:pass@api.example.com/next", True),
        ("https://@api.example.com/next", True),
        ("https://user@api.example.com:443/next", True),
        ("https://evil.example.com@api.example.com/next", True),
        (r"\\evil.example.com/x", True),
        (r"/\evil.example.com/x", True),
        (r"\/evil.example.com/x", True),
        ("\x01///evil.example.com/x", True),
        (" ///evil.example.com/x", True),
        ("https://api.example.com\t/next", True),
        ("ht\ttps://api.example.com/next", True),
        ("https://api.example.com:/next", True),
        ("https://api.example.com:0443/next", False),
        ("https://api.example.com/next ", False),
        ("https://api.example.com/next\t", False),
        ("/next ", False),
        (" /next\t", False),
        ("://evil.example.com/x", True),
        ("1http://evil.example.com/x", True),
        (":80/x", True),
        ("", True),
        ("/next", False),
        ("/a:b/c", False),
        ("next/page", False),
        ("./next", False),
        ("../next", False),
        ("?page=2", False),
        ("#frag", False),
    ],
)
async def test_redirect_off_host_is_refused(location, refused):
    fake = Fake(RawResponse(302, {"Location": location}, b""))
    conn = make(fake)
    if refused:
        with pytest.raises(EgressError, match="egress_refused"):
            await conn.request("GET", "/x")
    else:
        assert (await conn.request("GET", "/x")).status == 302


async def test_duplicate_location_headers_are_refused():
    raw = RawResponse(
        302, {"Location": "https://evil.example.com/x", "location": "/next"}, b""
    )
    with pytest.raises(EgressError, match="egress_refused"):
        await make(Fake(raw)).request("GET", "/x")


@pytest.mark.parametrize(
    ("conn_kw", "code"),
    [({}, "method_not_allowed"), ({"gate": lambda: False}, "permission_denied")],
)
async def test_rejected_method_text_is_not_audited(conn_kw, code):
    audit, fake = Audit(), Fake()
    conn = make(fake, authority=audit, **conn_kw)
    with pytest.raises(EgressError) as refused:
        await conn.request("BAD /secret?tok=1\r\n", "/x")
    assert refused.value.code == code
    assert fake.calls == []
    assert audit.events == [("crm", "-", code)]
    assert "BAD" not in repr(audit.events) and "secret" not in repr(audit.events)


@pytest.mark.parametrize(
    "bad_token",
    [
        "fabricated-secret\r\nX-Injected: 1",
        "fabricated secret",
        "fabricated-secret\u2603",
        "",
    ],
)
async def test_invalid_bound_secret_never_leaks_in_errors(bad_token):
    class BadSource:
        async def read(self, key):
            return bad_token

    secrets = create_secrets(
        parse_requirements([{"purpose": "crm-api", "description": "t"}]),
        {"crm-api": "k"},
        BadSource(),
    )
    audit, fake = Audit(), Fake()
    conn = make(
        fake,
        spec(auth={"secret": {"purpose": "crm-api"}}),
        secrets=secrets,
        authority=audit,
    )
    with pytest.raises(EgressError) as refused:
        await conn.request("GET", "/x")
    assert refused.value.code == "egress_failed"
    assert fake.calls == []
    assert audit.events == [("crm", "GET", "egress_failed")]
    tb = refused.value.__traceback__
    lib_locals = []
    while tb is not None:
        if "packages/" in tb.tb_frame.f_code.co_filename:
            lib_locals.append(repr(tb.tb_frame.f_locals))
        tb = tb.tb_next
    for text in (
        str(refused.value),
        "".join(traceback.format_exception(refused.value)),
        "\n".join(lib_locals),
        repr(audit.events),
    ):
        assert "fabricated-secret" not in text and "X-Injected" not in text


class FailingAudit:
    def __init__(self, *, allow_started=False):
        self.allow_started = allow_started
        self.events = []

    async def observe(self, connection, method, status, duration_ms):
        if self.allow_started and status == "started":
            self.events.append((connection, method, status))
            return
        raise RuntimeError("capture is down")


def _pre_send_cases():
    async def denied_permit(host, purpose, audience):
        return False

    class MissingSecret:
        async def read(self, key):
            return None

    missing_secrets = create_secrets(
        parse_requirements([{"purpose": "crm-api", "description": "t"}]),
        {"crm-api": "k"},
        MissingSecret(),
    )
    return [
        ("GET", "/x", {}, {"gate": lambda: False}, None, "permission_denied"),
        ("POST", "/x", {}, {"permit": denied_permit}, None, "permission_denied"),
        ("DELETE", "/x", {}, {}, None, "method_not_allowed"),
        ("GET", "//evil.example.com/secret", {}, {}, None, "invalid_request"),
        (
            "GET",
            "/x",
            {"headers": {"Authorization": "Bearer secret"}},
            {},
            None,
            "invalid_request",
        ),
        (
            "GET",
            "/x",
            {},
            {"secrets": missing_secrets},
            spec(auth={"secret": {"purpose": "crm-api"}}),
            "egress_failed",
        ),
    ]


@pytest.mark.parametrize(
    ("method", "path", "req_kw", "conn_kw", "specs", "code"),
    _pre_send_cases(),
    ids=[
        "closed-gate",
        "denied-permit",
        "method-not-allowed",
        "invalid-path",
        "forbidden-header",
        "unavailable-secret",
    ],
)
async def test_pre_send_refusals_are_audited_best_effort(
    method, path, req_kw, conn_kw, specs, code
):
    fake, audit = Fake(), Audit()
    conn = make(fake, specs, authority=audit, **conn_kw)
    with pytest.raises(EgressError) as refused:
        await conn.request(method, path, **req_kw)
    assert refused.value.code == code
    assert fake.calls == []
    assert audit.events == [("crm", method, code)]
    assert "evil.example.com" not in repr(audit.events)
    assert "secret" not in repr(audit.events)

    failing = FailingAudit()
    conn = make(fake, specs, authority=failing, **conn_kw)
    with pytest.raises(EgressError) as refused:
        await conn.request(method, path, **req_kw)
    assert refused.value.code == code
    assert fake.calls == []


class RaisingTransport:
    def __init__(self, error):
        self.error = error

    async def send(self, **kwargs):
        raise self.error


@pytest.mark.parametrize(
    ("method", "expected"), [("GET", "audit_unavailable"), ("POST", "uncertain")]
)
@pytest.mark.parametrize(
    ("transport", "specs"),
    [
        (Fake(RawResponse(302, {"Location": "https://evil.example.com/x"}, b"")), None),
        (Fake(RawResponse(200, {}, b"x" * 11)), spec(limits={"response_bytes": 10})),
        (RaisingTransport(EgressError("egress_refused")), None),
        (RaisingTransport(EgressError("egress_limit")), None),
        (RaisingTransport(EgressError("egress_failed")), None),
        (Fake(RawResponse(200, {}, b"ok")), None),
    ],
    ids=[
        "redirect-refused",
        "oversize-limit",
        "transport-refused",
        "transport-limit",
        "transport-failed",
        "success",
    ],
)
async def test_post_dispatch_unrecorded_endings_never_report_a_definite_outcome(
    method, expected, transport, specs
):
    audit = FailingAudit(allow_started=True)
    conn = make(transport, specs, authority=audit)
    with pytest.raises(EgressError) as refused:
        await conn.request(method, "/x")
    assert refused.value.code == expected
    assert audit.events == [("crm", method, "started")]


async def test_limits_lower_but_never_raise_the_host_caps():
    fake = Fake()
    conn = make(
        fake,
        spec(limits={"timeout_ms": 50_000, "response_bytes": 10}),
        caps=Caps(timeout_ms=1000, response_bytes=100, approved_hosts=HOSTS),
    )
    await conn.request("GET", "/x")
    assert (fake.calls[0]["timeout_ms"], fake.calls[0]["max_bytes"]) == (1000, 10)
    big = Fake(RawResponse(200, {}, b"x" * 11))
    with pytest.raises(EgressError, match="egress_limit"):
        await make(big, spec(limits={"response_bytes": 10})).request("GET", "/x")


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "a", "host": "127.0.0.1", "methods": ["GET"]},
        {"id": "a", "host": "*.example.com", "methods": ["GET"]},
        {"id": "a", "host": "example.com:8080", "methods": ["GET"]},
        {"id": "a", "host": "example.com", "methods": []},
        {"id": "a", "host": "example.com", "methods": ["TRACE"]},
        {
            "id": "a",
            "host": "example.com",
            "methods": ["GET"],
            "limits": {"timeout_ms": 0},
        },
        {"id": "a", "host": "example.com", "methods": ["GET"], "auth": {"secret": {}}},
        {"id": "a", "host": "example.com", "methods": ["GET"], "extra": 1},
    ],
)
def test_declarations_validate(bad):
    with pytest.raises(EgressError, match="invalid_requirement"):
        parse_connections([bad])
