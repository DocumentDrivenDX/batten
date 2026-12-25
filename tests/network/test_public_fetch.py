"""The public-fetch connection (CONTRACT-029, "Public fetch"): any public host on port 443 for
one declared, operator-approved connection, GET only, no credential, with the address rule, a
rate limit and an audit frame naming the host of every fetch."""

import pytest
from batten.network.egress import (
    Caps,
    EgressError,
    FetchRate,
    RawResponse,
    create_egress,
    parse_connections,
)
from batten.network.egress import _client as client_module
from batten.network.egress.https import HttpsTransport
from fake_net import PUBLIC, Net, Resolver, reply
from public_fetch_support import PUBLIC_ITEM, Audit, Clock, Fake, pages, refused


def test_the_declaration_is_parsed_with_no_host():
    (spec,) = parse_connections([PUBLIC_ITEM])
    assert spec.public and spec.host is None
    assert spec.methods == frozenset({"GET"})
    assert spec.public_per_minute == 3
    assert (spec.secret_purpose, spec.person_audience) == (None, None)


@pytest.mark.parametrize(
    "change",
    [
        {"host": "api.example.com"},
        {"methods": ["POST"]},
        {"methods": ["GET", "POST"]},
        {"auth": {"secret": {"purpose": "p"}}},
        {"auth": {"person": {"audience": "a"}}},
        {"public": {}},
        {"public": {"per_minute": 0}},
        {"public": {"per_minute": 601}},
        {"public": {"per_minute": True}},
        {"public": {"per_minute": "3"}},
        {"public": {"per_minute": 3, "hosts": ["*"]}},
        {"public": True},
    ],
)
def test_a_public_connection_is_get_only_with_no_credential_and_a_bounded_rate(change):
    with refused("invalid_requirement"):
        parse_connections([{**PUBLIC_ITEM, **change}])


def test_a_connection_names_a_host_or_is_public_and_only_one_is_public():
    with refused("invalid_requirement"):
        parse_connections([{"id": "x", "methods": ["GET"]}])
    with refused("invalid_requirement"):
        parse_connections([PUBLIC_ITEM, {**PUBLIC_ITEM, "id": "more"}])


async def test_a_fetch_goes_to_the_host_and_target_of_the_url():
    fake = Fake()
    connection = pages(fake)
    assert (
        await connection.fetch("https://docs.example.org/a/b?x=1&y=2")
    ).status == 200
    assert (await connection.fetch("https://Docs.Example.org:443")).status == 200
    assert [(c["host"], c["target"], c["method"]) for c in fake.calls] == [
        ("docs.example.org", "/a/b?x=1&y=2", "GET"),
        ("docs.example.org", "/", "GET"),
    ]


@pytest.mark.parametrize(
    "url",
    [
        "http://docs.example.org/",
        "https://93.184.216.34/",
        "https://[2606:2800:220:1::]/",
        "https://localhost/",
        "https://user@docs.example.org/",
        "https://user:pw@docs.example.org/",
        "https://docs.example.org:8443/",
        "https://docs.example.org:80/",
        "https://docs.example.org/a#frag",
        "https:///path",
        "https://docs.example.org/a b",
        "https://docs.example.org/\r\nHost: x",
        "https://docs.example.org\\@evil.example.com/",
        "ftp://docs.example.org/",
        "//docs.example.org/",
        "https://docs.example.org//evil.example.com/",
        "",
    ],
)
async def test_a_url_that_is_not_https_on_a_dns_name_at_port_443_is_refused(url):
    fake = Fake()
    with refused("invalid_request"):
        await pages(fake).fetch(url)
    assert fake.calls == []


async def test_the_public_connection_has_no_request_and_others_have_no_fetch():
    fake = Fake()
    with refused("invalid_request"):
        await pages(fake).request("GET", "/x")
    specs = parse_connections([
        {"id": "crm", "host": "api.example.com", "methods": ["GET"]}
    ])
    caps = Caps(approved_hosts=frozenset({"api.example.com"}))
    crm = create_egress(specs, fake, caps).connection("crm")
    with refused("invalid_request"):
        await crm.fetch("https://api.example.com/x")
    assert fake.calls == []


async def test_no_credential_and_no_trace_header_reach_a_public_host(monkeypatch):
    trace = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    monkeypatch.setattr(client_module, "outgoing_traceparent", lambda: trace)
    fake = Fake()
    connection = pages(fake)
    await connection.fetch("https://docs.example.org/", headers={"Accept": "text/html"})
    sent = {k.lower() for k in fake.calls[0]["headers"]}
    assert "authorization" not in sent and "traceparent" not in sent
    specs = parse_connections([
        {"id": "crm", "host": "api.example.com", "methods": ["GET"]}
    ])
    caps = Caps(approved_hosts=frozenset({"api.example.com"}))
    await create_egress(specs, fake, caps).connection("crm").request("GET", "/")
    assert fake.calls[1]["headers"]["traceparent"] == trace


@pytest.mark.parametrize(
    "name",
    [
        "Authorization",
        "Cookie",
        "Host",
        "traceparent",
        "X-Data",
        "Metadata-Flavor",
        "X-aws-ec2-metadata-token-ttl-seconds",
        "Proxy-Connection",
    ],
)
async def test_only_a_short_list_of_headers_may_go_to_a_public_host(name):
    fake = Fake()
    with refused("invalid_request"):
        await pages(fake).fetch("https://docs.example.org/", headers={name: "x"})
    assert fake.calls == []


async def test_the_listed_headers_go_out():
    fake = Fake()
    allowed = {
        "Accept": "text/html",
        "Accept-Language": "en",
        "User-Agent": "capture",
        "If-None-Match": '"e"',
        "If-Modified-Since": "Tue, 22 Dec 2026 00:00:00 GMT",
        "Range": "bytes=0-99",
    }
    await pages(fake).fetch("https://docs.example.org/", headers=allowed)
    assert set(allowed) <= set(fake.calls[0]["headers"])


async def test_a_redirect_is_returned_and_following_it_is_another_fetch():
    moved = RawResponse(301, {"Location": "https://other.example.net/p"}, b"")
    fake = Fake(moved)
    response = await pages(fake).fetch("https://docs.example.org/")
    assert response.status == 301
    assert response.headers["Location"] == "https://other.example.net/p"
    assert len(fake.calls) == 1


async def test_two_location_headers_are_still_refused():
    fake = Fake(RawResponse(302, {"Location": "/a", "location": "/b"}, b""))
    audit = Audit()
    with refused("egress_failed"):
        await pages(fake, authority=audit).fetch("https://docs.example.org/")
    assert audit.events[-1][2] == "egress_refused"


async def test_the_rate_is_the_lower_of_the_declaration_and_the_approval():
    clock = Clock()
    rates = FetchRate(clock)
    fake = Fake()
    audit = Audit()
    connection = pages(fake, rates=rates, authority=audit)
    for _ in range(3):
        await connection.fetch("https://docs.example.org/")
    with refused("rate_limited"):
        await connection.fetch("https://docs.example.org/")
    assert len(fake.calls) == 3
    assert audit.events[-1] == ("pages", "GET", "rate_limited", "docs.example.org")
    clock.now += 59.9
    with refused("rate_limited"):
        await connection.fetch("https://docs.example.org/")
    clock.now += 0.1
    await connection.fetch("https://docs.example.org/")
    assert len(fake.calls) == 4

    lower = pages(Fake(), caps=Caps(public_fetch={"pages": 1}), rates=FetchRate(clock))
    await lower.fetch("https://docs.example.org/")
    with refused("rate_limited"):
        await lower.fetch("https://docs.example.org/")


async def test_the_rate_spans_every_egress_built_from_one_counter():
    rates = FetchRate(Clock())
    fake = Fake()
    for _ in range(3):
        await pages(fake, rates=rates).fetch("https://docs.example.org/")
    with refused("rate_limited"):
        await pages(fake, rates=rates).fetch("https://docs.example.org/")


async def test_a_refused_url_does_not_use_the_rate():
    fake = Fake()
    connection = pages(fake, rates=FetchRate(Clock()))
    for _ in range(5):
        with refused("invalid_request"):
            await connection.fetch("http://docs.example.org/")
    for _ in range(3):
        await connection.fetch("https://docs.example.org/")


async def test_every_fetch_is_audited_with_its_host_and_never_its_path_or_query():
    audit = Audit()
    connection = pages(Fake(), authority=audit)
    await connection.fetch("https://docs.example.org/secret/path?token=abc")
    with refused("invalid_request"):
        await connection.fetch("http://docs.example.org/")
    assert audit.events == [
        ("pages", "GET", "started", "docs.example.org"),
        ("pages", "GET", 200, "docs.example.org"),
        ("pages", "GET", "invalid_request", "-"),
    ]
    assert "secret" not in repr(audit.events) and "abc" not in repr(audit.events)


async def test_a_live_approval_is_asked_before_every_fetch():
    answers = [True, False]
    asked = []

    async def permit(connection):
        asked.append(connection)
        return answers.pop(0)

    fake = Fake()
    connection = pages(fake, public_permit=permit)
    await connection.fetch("https://docs.example.org/")
    with refused("permission_denied"):
        await connection.fetch("https://docs.example.org/")
    assert asked == ["pages", "pages"]
    assert len(fake.calls) == 1


async def test_a_closed_scope_stops_the_fetch():
    fake = Fake()
    with refused("permission_denied"):
        await pages(fake, gate=lambda: False).fetch("https://docs.example.org/")
    assert fake.calls == []


@pytest.mark.parametrize(
    "answer",
    [["10.0.0.5"], ["169.254.169.254"], ["127.0.0.1"], [PUBLIC, "192.168.1.1"]],
)
async def test_the_address_rule_refuses_a_name_with_any_non_public_answer(answer):
    net = Net(reply(200, b"x"))
    transport = HttpsTransport(
        resolver=Resolver(answer), connect=net.connect, wrap=net.wrap
    )
    audit = Audit()
    with refused("egress_failed"):
        await pages(transport, authority=audit).fetch("https://internal.example.org/x")
    assert net.connects == []
    assert audit.events[-1][2:] == ("egress_refused", "internal.example.org")


async def test_a_private_name_and_a_missing_name_look_the_same_to_the_caller():
    def resolver(host, port):
        if host == "missing.example.org":
            raise OSError("no such name")
        return ["10.0.0.5"]

    net = Net(reply(200, b"x"))
    transport = HttpsTransport(resolver=resolver, connect=net.connect, wrap=net.wrap)
    audit = Audit()
    connection = pages(transport, authority=audit)
    seen = []
    for name in ("private.example.org", "missing.example.org"):
        with pytest.raises(EgressError) as error:
            await connection.fetch(f"https://{name}/")
        seen.append((error.value.code, str(error.value)))
    assert seen[0] == seen[1] == ("egress_failed", "egress_failed: pages")
    outcomes = [e[2] for e in audit.events if e[2] != "started"]
    assert outcomes == ["egress_refused", "egress_failed"]
    assert net.connects == []


async def test_a_public_answer_is_connected_to_with_tls_for_the_fetched_name():
    net = Net(reply(200, b"page"))
    transport = HttpsTransport(
        resolver=Resolver([PUBLIC]), connect=net.connect, wrap=net.wrap
    )
    response = await pages(transport).fetch("https://docs.example.org/p")
    assert response.body == b"page"
    assert net.connects[0][0] == (PUBLIC, 443)
    assert net.wraps == ["docs.example.org"]
    assert bytes(net.sockets[0].sent).startswith(b"GET /p HTTP/1.1")


async def test_a_query_outside_printable_ascii_is_refused():
    fake = Fake()
    for url in (
        "https://docs.example.org/a?q=\u00e9",
        "https://docs.example.org/a?q=a b",
    ):
        with refused("invalid_request"):
            await pages(fake).fetch(url)
    assert fake.calls == []


async def test_a_url_over_the_length_cap_is_refused():
    fake = Fake()
    url = "https://docs.example.org/" + "a" * 8192
    with refused("invalid_request"):
        await pages(fake).fetch(url)
    assert fake.calls == []


async def test_an_allowed_header_value_is_capped():
    fake = Fake()
    connection = pages(fake)
    await connection.fetch(
        "https://docs.example.org/", headers={"User-Agent": "a" * 256}
    )
    with refused("invalid_request"):
        await connection.fetch(
            "https://docs.example.org/", headers={"User-Agent": "a" * 257}
        )
    assert len(fake.calls) == 1
