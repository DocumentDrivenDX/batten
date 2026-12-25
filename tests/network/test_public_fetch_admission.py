"""Admission of the public-fetch connection (CONTRACT-029, "Public fetch", rules 1, 3 and 4):
operator approval, an isolated transport whose policy refuses every kind of private answer,
and pools of its own."""

import asyncio
import threading

import pytest
from batten.network.egress import Caps, create_egress, parse_connections
from batten.network.egress import _public as public_module
from batten.network.egress.address import PRIVATE_ALLOWED, PUBLIC_ONLY
from batten.network.egress.https import HttpsTransport
from fake_net import PUBLIC, Net, reply
from public_fetch_support import PUBLIC_ITEM, Fake, pages, refused


def test_admission_needs_the_operator_approval_of_that_connection():
    with refused("capability_unavailable"):
        pages(caps=Caps())
    with refused("capability_unavailable"):
        pages(caps=Caps(public_fetch={"other": 10}))
    with refused("capability_unavailable"):
        pages(caps=Caps(approved_hosts=frozenset({"api.example.com"})))


def test_admission_needs_a_transport_with_isolated_pools_that_keep_the_address_rule():
    class Unchecked:
        address_policy = PUBLIC_ONLY

        async def send(self, **kwargs):
            raise AssertionError

    with refused("capability_unavailable"):
        pages(Unchecked())
    assert pages(HttpsTransport()) is not None


class OneThrough:
    """A policy that refuses every private answer except one."""

    def __init__(self, through):
        self.through = through

    def check(self, addresses):
        if list(addresses) == [self.through]:
            return list(addresses)
        return PUBLIC_ONLY.check(addresses)


REQUIRED_PROBES = (
    "10.0.0.1",
    "172.16.0.1",
    "192.168.0.1",
    "127.0.0.1",
    "169.254.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "0.0.0.0",
    "::1",
    "fe80::1",
    "fd00::1",
    "::ffff:10.0.0.1",
    "64:ff9b::a00:1",
)


def test_every_required_probe_is_tried():
    assert set(REQUIRED_PROBES) <= set(public_module.PRIVATE_PROBES)


@pytest.mark.parametrize("through", REQUIRED_PROBES)
def test_a_policy_that_lets_any_one_kind_of_private_answer_through_is_refused(through):
    class Leaky(Fake):
        address_policy = OneThrough(through)

    with refused("capability_unavailable"):
        pages(Leaky())


@pytest.mark.parametrize(
    "probe",
    ["::1", "fe80::1", "100.64.0.1", "169.254.169.254", "::ffff:10.0.0.1"],
)
def test_the_probes_cover_every_kind_the_address_rule_refuses(probe):
    assert probe in public_module.PRIVATE_PROBES
    with refused("egress_refused"):
        PUBLIC_ONLY.check([probe])


def test_the_public_fetch_pools_keep_the_address_rule_even_with_private_hosts_allowed():
    shared = HttpsTransport(allow_private_hosts=True)
    fetcher = shared.isolated()
    assert fetcher is not shared and fetcher is shared.isolated()
    assert fetcher.address_policy is PUBLIC_ONLY
    assert pages(shared) is not None


async def test_stalled_public_fetches_leave_approved_hosts_their_own_threads():
    release = threading.Event()

    def resolver(host, port):
        if host != "api.example.com":
            release.wait(5)
        return [PUBLIC]

    net = Net(reply(200, b"ok"))
    transport = HttpsTransport(
        resolver=resolver, connect=net.connect, wrap=net.wrap, max_concurrent=2
    )
    specs = parse_connections([
        PUBLIC_ITEM,
        {"id": "crm", "host": "api.example.com", "methods": ["GET"]},
    ])
    caps = Caps(
        approved_hosts=frozenset({"api.example.com"}), public_fetch={"pages": 600}
    )
    egress = create_egress(specs, transport, caps)
    fetch = egress.connection("pages")
    stalled = [
        asyncio.ensure_future(fetch.fetch(f"https://slow{i}.example.org/"))
        for i in range(3)
    ]
    try:
        await asyncio.sleep(0.05)
        reply_ = await egress.connection("crm").request("GET", "/x")
        assert reply_.status == 200
    finally:
        release.set()
        await asyncio.gather(*stalled, return_exceptions=True)


def test_the_azure_platform_address_is_refused_by_both_policies():
    for policy in (PUBLIC_ONLY, PRIVATE_ALLOWED):
        with refused("egress_refused"):
            policy.check(["168.63.129.16"])


def test_a_policy_without_a_check_is_refused():
    class Unchecked(Fake):
        address_policy = object()

    with refused("capability_unavailable"):
        pages(Unchecked())


def test_an_isolated_transport_that_raises_is_refused_at_admission():
    class Broken(Fake):
        def isolated(self):
            raise RuntimeError("no pools")

    with refused("capability_unavailable"):
        pages(Broken())
