"""Named egress conformance cases: address policy, pinned connect, deadline and audit.

They run the real `HttpsTransport` and `http.client` over a scripted resolver and fake
sockets (`fake_net.py`). The same cases apply to every host that binds this transport."""

import socket
import time
import traceback

import pytest
from batten.network.egress import Caps, EgressError, create_egress, parse_connections
from batten.network.egress.https import HttpsTransport
from batten.secrets import create_secrets, parse_requirements
from fake_net import OTHER_PUBLIC, PUBLIC, Net, Resolver, reply

HOST = "api.example.com"
HOSTS = frozenset({HOST})
TOKEN = "fabricated-egress-token"


class Audit:
    def __init__(self):
        self.events = []

    async def observe(self, connection, method, status, duration_ms):
        self.events.append((connection, method, status))


class Source:
    async def read(self, key):
        return TOKEN


def transport(net, resolver, **kw):
    return HttpsTransport(resolver=resolver, connect=net.connect, wrap=net.wrap, **kw)


def connection(
    net, resolver, *, audit=None, permit=None, secret=False, caps=None, **kw
):
    item = {"id": "c", "host": HOST, "methods": ["GET", "POST"]}
    secrets = None
    if secret:
        item["auth"] = {"secret": {"purpose": "p"}}
        secrets = create_secrets(
            parse_requirements([{"purpose": "p", "description": "d"}]),
            {"p": "k"},
            Source(),
        )
    caps = caps or Caps(approved_hosts=HOSTS, secret_hosts={"p": HOSTS})
    egress = create_egress(
        parse_connections([item]),
        transport(net, resolver, **kw),
        caps,
        secrets=secrets,
        authority=audit,
        permit=permit,
    )
    return egress.connection("c")


async def refused(conn, net):
    with pytest.raises(EgressError) as error:
        await conn.request("GET", "/x")
    assert net.connects == [] and not net.sockets
    return error.value


@pytest.mark.parametrize(
    "answer",
    [
        ["10.0.0.5"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["::ffff:127.0.0.1"],
        ["::ffff:169.254.169.254"],
        [PUBLIC, "10.0.0.5"],
        [],
    ],
    ids=[
        "private",
        "loopback",
        "metadata",
        "mapped",
        "mapped-metadata",
        "mixed",
        "empty",
    ],
)
async def test_a_non_public_answer_is_refused_before_any_connect(answer):
    net, audit = Net(), Audit()
    error = await refused(connection(net, Resolver(answer), audit=audit), net)
    assert error.code == "egress_refused"
    assert "10.0.0.5" not in str(error) and HOST not in str(error)
    assert audit.events == [("c", "GET", "started"), ("c", "GET", "egress_refused")]


async def test_rebinding_between_requests_is_refused_on_the_second():
    net = Net()
    conn = connection(net, Resolver([PUBLIC], ["10.0.0.5"]))
    assert (await conn.request("GET", "/x")).status == 200
    with pytest.raises(EgressError, match="egress_refused"):
        await conn.request("GET", "/x")
    assert len(net.connects) == 1


async def test_connect_goes_to_the_checked_address_and_resolves_once():
    net, resolver = Net(), Resolver([PUBLIC, OTHER_PUBLIC], ["10.0.0.5"])
    await connection(net, resolver).request("GET", "/x")
    assert [addr for addr, _ in net.connects] == [(PUBLIC, 443)]
    assert resolver.calls == [(HOST, 443)]
    assert net.wraps == [HOST]  # TLS is verified against the approved name, not the IP
    assert b"Host: api.example.com" in bytes(net.sockets[0].sent)


async def test_a_refused_connect_tries_the_next_checked_address_then_hides_the_cause():
    net = Net(refuse=True)
    with pytest.raises(EgressError) as error:
        await connection(net, Resolver([PUBLIC, OTHER_PUBLIC])).request("GET", "/x")
    assert error.value.code == "egress_failed" and "private" not in str(error.value)
    assert [addr for addr, _ in net.connects] == [(PUBLIC, 443), (OTHER_PUBLIC, 443)]


async def test_the_opt_in_reaches_a_private_answer_but_never_metadata():
    net = Net()
    conn = connection(net, Resolver(["10.0.0.5"]), allow_private_hosts=True)
    assert (await conn.request("GET", "/x")).status == 200
    assert net.connects[0][0] == ("10.0.0.5", 443)
    other = Net()
    with pytest.raises(EgressError, match="egress_refused"):
        await connection(
            other, Resolver(["169.254.169.254"]), allow_private_hosts=True
        ).request("GET", "/x")
    assert other.connects == []


async def test_redirects_are_not_followed_off_host_and_same_host_is_returned():
    net = Net(reply(302, b"", {"Location": "https://evil.example.net/x"}))
    with pytest.raises(EgressError, match="egress_refused"):
        await connection(net, Resolver([PUBLIC])).request("GET", "/x")
    assert len(net.connects) == 1
    net = Net(reply(302, b"", {"Location": "/elsewhere"}))
    got = await connection(net, Resolver([PUBLIC])).request("GET", "/x")
    assert got.status == 302 and len(net.connects) == 1


async def test_duplicate_wire_location_headers_are_refused():
    wire = (
        b"HTTP/1.1 302 Found\r\n"
        b"Location: https://evil.example.com/x\r\n"
        b"Location: /next\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    net = Net(wire)
    with pytest.raises(EgressError, match="egress_refused"):
        await connection(net, Resolver([PUBLIC])).request("GET", "/x")


async def test_authenticated_duplicate_wire_location_never_leaks_secret_in_frames():
    wire = (
        b"HTTP/1.1 302 Found\r\n"
        b"Location: https://evil.example.com/x\r\n"
        b"Location: /next\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    with pytest.raises(EgressError) as error:
        await connection(Net(wire), Resolver([PUBLIC]), secret=True).request(
            "GET", "/x"
        )
    assert error.value.code == "egress_refused"
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    tb = error.value.__traceback__
    while tb is not None:
        if "packages/" in tb.tb_frame.f_code.co_filename:
            assert TOKEN not in repr(tb.tb_frame.f_locals)
        tb = tb.tb_next
    shown = "".join(
        traceback.TracebackException.from_exception(
            error.value, capture_locals=True
        ).format()
    )
    assert TOKEN not in shown

    with pytest.raises(EgressError) as direct:
        await transport(Net(wire), Resolver([PUBLIC])).send(
            host=HOST,
            method="GET",
            target="/x",
            headers={"Authorization": f"Bearer {TOKEN}"},
            body=None,
            timeout_ms=1000,
            max_bytes=1024,
        )
    assert direct.value.code == "egress_refused"
    assert direct.value.__context__ is None
    assert direct.value.__cause__ is None
    tb = direct.value.__traceback__
    while tb is not None:
        if "packages/" in tb.tb_frame.f_code.co_filename:
            assert TOKEN not in repr(tb.tb_frame.f_locals)
        tb = tb.tb_next


@pytest.mark.parametrize(
    "bad_token", ["fabricated-secret\r\nX-Bad: 1", "fabricated-secret\u2603"]
)
async def test_invalid_bound_bearer_never_leaks_through_https_transport(bad_token):
    class BadSource:
        async def read(self, key):
            return bad_token

    net = Net()
    secrets = create_secrets(
        parse_requirements([{"purpose": "p", "description": "d"}]),
        {"p": "k"},
        BadSource(),
    )
    egress = create_egress(
        parse_connections([
            {
                "id": "c",
                "host": HOST,
                "methods": ["GET"],
                "auth": {"secret": {"purpose": "p"}},
            }
        ]),
        transport(net, Resolver([PUBLIC])),
        Caps(approved_hosts=HOSTS, secret_hosts={"p": HOSTS}),
        secrets=secrets,
    )
    with pytest.raises(EgressError) as error:
        await egress.connection("c").request("GET", "/x")
    assert error.value.code == "egress_failed" and net.connects == []
    tb = error.value.__traceback__
    lib_locals = []
    while tb is not None:
        if "packages/" in tb.tb_frame.f_code.co_filename:
            lib_locals.append(repr(tb.tb_frame.f_locals))
        tb = tb.tb_next
    formatted = "".join(traceback.format_exception(error.value))
    for text in (str(error.value), formatted, "\n".join(lib_locals)):
        assert "fabricated-secret" not in text and "X-Bad" not in text


@pytest.mark.parametrize(
    "bad_header",
    ["Bearer fabricated-secret\r\nX-Bad: 1", "Bearer fabricated-secret\u2603"],
)
async def test_direct_https_transport_invalid_bearer_never_leaks(bad_header):
    net = Net()
    with pytest.raises(EgressError) as error:
        await transport(net, Resolver([PUBLIC])).send(
            host=HOST,
            method="GET",
            target="/x",
            headers={"Authorization": bad_header},
            body=None,
            timeout_ms=1000,
            max_bytes=1024,
        )
    assert error.value.code == "egress_failed"
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    tb = error.value.__traceback__
    lib_locals = []
    while tb is not None:
        if "packages/" in tb.tb_frame.f_code.co_filename:
            lib_locals.append(repr(tb.tb_frame.f_locals))
        tb = tb.tb_next
    formatted = "".join(traceback.format_exception(error.value))
    for text in (str(error.value), formatted, "\n".join(lib_locals)):
        assert "fabricated-secret" not in text and "X-Bad" not in text


async def test_an_oversize_body_is_egress_limit_and_reads_stop_at_the_cap():
    net = Net(reply(200, b"x" * 100))
    conn = connection(
        net, Resolver([PUBLIC]), caps=Caps(response_bytes=10, approved_hosts=HOSTS)
    )
    with pytest.raises(EgressError, match="egress_limit"):
        await conn.request("GET", "/x")


async def test_a_slow_drip_body_hits_the_total_deadline_and_frees_the_thread():
    net = Net(reply(200, b"x" * 100_000, length=100_000), drip=0.01)
    conn = connection(
        net, Resolver([PUBLIC]), caps=Caps(timeout_ms=300, approved_hosts=HOSTS)
    )
    started = time.monotonic()
    with pytest.raises(EgressError) as error:
        await conn.request("GET", "/x")
    assert error.value.code == "egress_limit"
    assert time.monotonic() - started < 1.5
    assert net.sockets[0].closed


async def test_slow_drip_headers_hit_the_same_deadline():
    net = Net(b"HTTP/1.1 200 OK\r\n" + b"X-A: b\r\n" * 50_000, drip=0.01)
    conn = connection(
        net, Resolver([PUBLIC]), caps=Caps(timeout_ms=300, approved_hosts=HOSTS)
    )
    with pytest.raises(EgressError, match="egress_limit"):
        await conn.request("GET", "/x")
    assert net.sockets[0].closed


async def test_a_socket_timeout_maps_to_egress_limit_and_other_errors_to_failed():
    class Slow(Net):
        def connect(self, address, timeout):
            raise socket.timeout("/private/detail")

    with pytest.raises(EgressError) as error:
        await connection(Slow(), Resolver([PUBLIC])).request("GET", "/x")
    assert error.value.code == "egress_limit" and "private" not in str(error.value)


async def test_the_connection_uses_port_443_and_closes():
    net = Net(reply(200, b"hello"))
    got = await connection(net, Resolver([PUBLIC])).request("GET", "/x")
    assert got.body == b"hello" and net.connects[0][0][1] == 443
    assert net.sockets[0].closed


async def test_revoked_host_and_pairing_stop_the_next_request():
    live = {"host": True, "pair": True}

    async def permit(host, purpose, audience):
        return live["host"] and (purpose is None or live["pair"])

    net = Net()
    conn = connection(net, Resolver([PUBLIC]), permit=permit, secret=True)
    assert (await conn.request("GET", "/x")).status == 200
    live["pair"] = False
    with pytest.raises(EgressError, match="permission_denied"):
        await conn.request("GET", "/x")
    live["pair"], live["host"] = True, False
    with pytest.raises(EgressError, match="permission_denied"):
        await conn.request("GET", "/x")
    assert len(net.connects) == 1


async def test_an_unapproved_host_and_a_disallowed_method_never_reach_the_network():
    net = Net()
    with pytest.raises(EgressError, match="capability_unavailable"):
        connection(net, Resolver([PUBLIC]), caps=Caps())
    conn = connection(net, Resolver([PUBLIC]))
    with pytest.raises(EgressError, match="method_not_allowed"):
        await conn.request("DELETE", "/x")
    assert net.connects == []


async def test_audit_and_errors_omit_url_headers_body_address_and_secret():
    net, audit = Net(reply(200, b"BODYTEXT")), Audit()
    conn = connection(net, Resolver([PUBLIC]), audit=audit, secret=True)
    await conn.request("POST", "/secret/path", query={"q": "1"}, json={"k": "BODY-IN"})
    with pytest.raises(EgressError):
        await connection(Net(), Resolver(["10.0.0.5"]), audit=audit).request(
            "GET", "/y"
        )
    text = repr(audit.events)
    for hidden in (
        TOKEN,
        PUBLIC,
        "10.0.0.5",
        "secret/path",
        "q=1",
        "BODY-IN",
        "BODYTEXT",
    ):
        assert hidden not in text
    assert audit.events == [
        ("c", "POST", "started"),
        ("c", "POST", 200),
        ("c", "GET", "started"),
        ("c", "GET", "egress_refused"),
    ]
    assert TOKEN.encode() in bytes(net.sockets[0].sent)  # sent to the paired host only


@pytest.mark.parametrize("host", ["local", "databricks"])
async def test_each_hosts_binding_applies_the_address_policy_by_default(
    host, monkeypatch, tmp_path
):
    from batten.hosting.databricks._egress import egress_binding
    from batten.hosting.local._profile import _egress

    binding = egress_binding() if host == "databricks" else _egress({})
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda name, port, type: [(socket.AF_INET, type, 6, "", ("10.0.0.5", port))],
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("connected")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    with pytest.raises(EgressError, match="egress_refused"):
        await binding.transport.send(
            host=HOST,
            method="GET",
            target="/",
            headers={},
            body=None,
            timeout_ms=500,
            max_bytes=10,
        )


@pytest.mark.parametrize(
    "data",
    [
        b"garbage\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\nshort",
        b"HTTP/1.1 200 OK\r\n" + b"X: " + b"a" * 70000 + b"\r\n\r\n",
    ],
    ids=["bad-status", "incomplete-read", "line-too-long"],
)
async def test_malformed_replies_are_egress_failed_without_server_text(data):
    net = Net(data)
    with pytest.raises(EgressError) as error:
        await connection(net, Resolver([PUBLIC])).request("GET", "/x")
    assert error.value.code == "egress_failed" and "garbage" not in str(error.value)
    assert net.sockets[0].closed


async def test_a_hung_resolver_hits_the_deadline_and_cannot_pile_up_threads():
    import threading

    release = threading.Event()

    def hung(host, port):
        release.wait(5)
        return [PUBLIC]

    net = Net()
    conn = connection(
        net, hung, caps=Caps(timeout_ms=200, approved_hosts=HOSTS), max_concurrent=2
    )
    started = time.monotonic()
    try:
        for _ in range(4):
            with pytest.raises(EgressError, match="egress_limit"):
                await conn.request("GET", "/x")
        assert time.monotonic() - started < 3
        assert net.connects == []
    finally:
        release.set()
