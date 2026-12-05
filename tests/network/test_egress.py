import pytest
from batten.network.egress import (
    Caps,
    EgressError,
    RawResponse,
    create_egress,
    parse_connections,
)
from batten.network.egress.https import HttpsTransport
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
    assert audit.events == [("crm", "POST", 200)]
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
        ("/next", False),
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


class FakeHttps:
    def __init__(self, status=200, body=b"hello", fail=False):
        self.status, self.body, self.fail, self.seen = status, body, fail, {}

    def __call__(self, host, port, timeout):
        self.seen.update(host=host, port=port, timeout=timeout)
        return self

    def request(self, method, target, body, headers):
        self.seen.update(method=method, target=target)
        if self.fail:
            raise OSError("/private/detail")

    def getresponse(self):
        outer = self

        class Reply:
            status = outer.status

            def read(self, n):
                return outer.body[:n]

            def getheaders(self):
                return [("Location", "https://x.example.com/")]

        return Reply()

    def close(self):
        self.seen["closed"] = True


async def test_https_transport_uses_443_bounds_body_and_hides_errors():
    fake = FakeHttps(302, b"0123456789")
    raw = await HttpsTransport(fake).send(
        host="api.example.com",
        method="GET",
        target="/x",
        headers={},
        body=None,
        timeout_ms=500,
        max_bytes=4,
    )
    assert fake.seen["port"] == 443 and fake.seen["closed"]
    assert (raw.body, raw.truncated, raw.status) == (b"0123", True, 302)
    with pytest.raises(EgressError) as error:
        await HttpsTransport(FakeHttps(fail=True)).send(
            host="api.example.com",
            method="GET",
            target="/x",
            headers={},
            body=None,
            timeout_ms=500,
            max_bytes=4,
        )
    assert "private" not in str(error.value)
