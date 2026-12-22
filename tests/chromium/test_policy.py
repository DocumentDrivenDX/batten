import pytest
from batten.chromium import AddressPolicy
from batten.chromium._policy import RequestPolicy

POLICY = AddressPolicy()


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254",
        "100.100.100.200", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255",
        "168.63.129.16", "198.18.0.1", "::1", "::", "fe80::1", "fd00:ec2::254", "ff02::1",
        "::ffff:127.0.0.1", "::ffff:169.254.169.254", "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe",
        "2002:7f00:1::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "not-an-address",
    ],
)  # fmt: skip
def test_non_public_addresses_are_denied(address):
    assert not POLICY.allows(address)


@pytest.mark.parametrize(
    "address", ["93.184.216.34", "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"]
)
def test_public_addresses_are_allowed(address):
    assert POLICY.allows(address)


def test_every_answer_must_pass_and_an_empty_answer_fails():
    assert POLICY.all_allowed(["93.184.216.34"])
    assert not POLICY.all_allowed(["93.184.216.34", "10.0.0.1"])
    assert not POLICY.all_allowed([])


def test_operator_deny_list_adds_to_the_defaults():
    assert not AddressPolicy(deny=["93.184.216.0/24"]).allows("93.184.216.34")


def test_allow_private_is_off_by_default_and_opts_in():
    assert AddressPolicy(allow_private=True).allows("10.0.0.1")
    assert not AddressPolicy(allow_private=True, deny=["10.0.0.0/8"]).allows("10.0.0.1")


@pytest.mark.parametrize(
    "address",
    [
        "::ffff:168.63.129.16",
        "64:ff9b::168.63.129.16",
        "64:ff9b::a83f:8110",
        "2002:a83f:8110::1",
    ],
)
def test_extra_denied_is_blocked_inside_embedded_ipv4_forms(address):
    assert not POLICY.allows(address)
    assert not AddressPolicy(allow_private=True).allows(address)
    assert not POLICY.all_allowed(["93.184.216.34", address])


def test_operator_deny_list_checks_embedded_ipv4_and_outer_ipv6():
    public_deny = AddressPolicy(deny=["93.184.216.0/24"])
    for blocked in (
        "::ffff:93.184.216.34",
        "64:ff9b::93.184.216.34",
        "2002:5db8:d822::1",
    ):
        assert not public_deny.allows(blocked)
    assert public_deny.allows("64:ff9b::8.8.8.8")
    assert public_deny.allows("2002:0808:0808::1")

    private_deny = AddressPolicy(allow_private=True, deny=["10.0.0.0/8"])
    for blocked in (
        "::ffff:10.0.0.1",
        "64:ff9b::10.0.0.1",
        "2002:0a00:0001::1",
    ):
        assert not private_deny.allows(blocked)

    assert not AddressPolicy(deny=["64:ff9b::/96"]).allows("64:ff9b::8.8.8.8")
    assert not AddressPolicy(deny=["2002::/16"]).allows("2002:0808:0808::1")


def _policy(budget=10):
    return RequestPolicy(["brand.example.com/public", "docs.example.com"], budget)


@pytest.mark.parametrize(
    ("url", "method", "allowed"),
    [
        ("https://brand.example.com/public", "GET", True),
        ("https://brand.example.com/public/a/b.png?x=1", "GET", True),
        ("https://brand.example.com:443/public/a", "HEAD", True),
        ("https://docs.example.com/anything", "OPTIONS", True),
        ("http://brand.example.com/public/a", "GET", False),
        ("https://brand.example.com:8443/public/a", "GET", False),
        ("https://brand.example.com/public/a", "POST", False),
        ("https://brand.example.com/publicity", "GET", False),
        ("https://brand.example.com/admin", "GET", False),
        ("https://brand.example.com/public/../admin", "GET", False),
        ("https://brand.example.com/public/%2e%2e/admin", "GET", False),
        ("https://brand.example.com/public%2f..%2fadmin", "GET", False),
        ("https://brand.example.com/public/a%5cb", "GET", False),
        ("https://evil.example.com/public/a", "GET", False),
        ("https://user@brand.example.com/public/a", "GET", False),
        ("https://127.0.0.1/public", "GET", False),
        ("file:///etc/passwd", "GET", False),
        ("data:text/html,x", "GET", False),
        ("wss://brand.example.com/public/s", "GET", False),
        ("https://[::1]/public", "GET", False),
    ],
)  # fmt: skip
def test_request_policy(url, method, allowed):
    assert _policy().allows(url, method) is allowed


def test_the_request_budget_counts_every_request():
    policy = _policy(budget=2)
    assert policy.allows("https://docs.example.com/a", "GET")
    assert policy.allows("https://docs.example.com/b", "GET")
    assert not policy.allows("https://docs.example.com/c", "GET")
