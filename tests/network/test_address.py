"""The address policy over a table of fabricated answers (CONTRACT-029, rule 2)."""

from ipaddress import ip_address

import pytest
from batten.network.egress import EgressError
from batten.network.egress.address import (
    PRIVATE_ALLOWED,
    PUBLIC_ONLY,
    public_unicast_only,
    system_resolver,
)

PUBLIC = [
    "93.184.216.34",
    "8.8.8.8",
    "2606:2800:220:1:248:1893:25c8:1946",
    "::ffff:8.8.8.8",
    "2002:0808:0808::1",
    "64:ff9b::808:808",
]
REFUSED = [
    "10.0.0.5",
    "172.16.4.1",
    "192.168.1.1",
    "127.0.0.1",
    "169.254.169.254",
    "169.254.10.10",
    "0.0.0.0",
    "100.64.0.1",
    "224.0.0.1",
    "255.255.255.255",
    "240.0.0.1",
    "::1",
    "::",
    "fe80::1",
    "fc00::1",
    "fd00:ec2::254",
    "ff02::1",
    "::ffff:127.0.0.1",
    "::ffff:10.1.2.3",
    "::ffff:169.254.169.254",
    "192.0.2.1",
    "198.18.0.1",
    "2001:db8::1",
    "2001::1",
    "100::1",
    "2002:7f00:1::1",
    "2002:0a00:0001::1",
    "64:ff9b::a00:1",
    "64:ff9b::7f00:1",
    "64:ff9b:1::1",
    "fec0::1",
    "fe80::1%eth0",
    "not-an-address",
    "",
]


@pytest.mark.parametrize("answer", PUBLIC)
def test_public_unicast_answers_pass(answer):
    assert public_unicast_only([answer]) == [str(ip_address(answer))]


@pytest.mark.parametrize("answer", REFUSED)
def test_every_other_answer_is_refused_without_naming_it(answer):
    with pytest.raises(EgressError) as error:
        public_unicast_only([answer])
    assert error.value.code == "egress_refused"
    assert answer not in str(error.value) or answer == ""


def test_one_bad_answer_refuses_the_name_and_an_empty_answer_does_too():
    with pytest.raises(EgressError, match="egress_refused"):
        public_unicast_only([PUBLIC[0], "10.0.0.5"])
    with pytest.raises(EgressError, match="egress_refused"):
        public_unicast_only([])


def test_the_opt_in_lets_private_answers_through_but_not_metadata_or_the_unspecified():
    ok = ["10.0.0.5", "127.0.0.1", "fd12::1", "::ffff:192.168.1.1", PUBLIC[0]]
    assert PRIVATE_ALLOWED.check(ok) == ok
    for bad in (
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "fd00:ec2::254",
        "0.0.0.0",
        "224.0.0.1",
        "::",
    ):
        with pytest.raises(EgressError, match="egress_refused"):
            PRIVATE_ALLOWED.check([bad])
    with pytest.raises(EgressError, match="egress_refused"):
        PRIVATE_ALLOWED.check([])
    assert PUBLIC_ONLY.check([PUBLIC[0]]) == [PUBLIC[0]]


def test_the_system_resolver_dedupes_in_order(monkeypatch):
    import socket

    def fake(host, port, type):
        return [
            (socket.AF_INET, type, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, type, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET6, type, 6, "", ("2606:2800::1", port, 0, 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    assert system_resolver("api.example.com", 443) == ["93.184.216.34", "2606:2800::1"]
