"""Which addresses an approved host name may resolve to (CONTRACT-029, rule 2).

Approving a host name is not approving every address its DNS answer can name. After the name
is resolved, every answer must be a public unicast address: not loopback, private,
link-local (cloud metadata included), CGNAT, unique-local, unspecified, multicast or
reserved, and not an IPv4-mapped, 6to4, Teredo or NAT64 form that embeds one of those. One
bad answer refuses the name, an empty answer is refused, and the refusal carries no address.

The module opens no socket when imported; `system_resolver` is the only function that
resolves, and callers may pass their own. The browser proxy applies the same rule."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Sequence
from typing import Protocol

from batten.network.egress import EgressError

Resolver = Callable[[str, int], Sequence[str]]
"""Resolves a host name and port to textual addresses, in connection order."""

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


def _nets(*texts: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return tuple(ipaddress.ip_network(text) for text in texts)


# Explicit tables, so the answer does not depend on how a Python patch release classifies a
# range. IPv4 is global unicast unless it is in one of these.
V4_BLOCKED = _nets(
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.88.99.0/24",
    "168.63.129.16/32",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
# IPv6 is global unicast only inside 2000::/3 and outside these. Mapped, 6to4 and NAT64
# forms are unwrapped and judged as the IPv4 address they carry.
V6_GLOBAL = ipaddress.ip_network("2000::/3")
V6_BLOCKED = _nets(
    "2001::/23",
    "2001:db8::/32",
    "3fff::/20",
)
V4_PRIVATE_REFUSED = _nets(
    "0.0.0.0/8",
    "168.63.129.16/32",
    "169.254.169.254/32",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
V6_PRIVATE_REFUSED = _nets("::/128", "fd00:ec2::254/128", "ff00::/8")
MAPPED = ipaddress.ip_network("::ffff:0:0/96")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
SIXTOFOUR = ipaddress.ip_network("2002::/16")


class AddressPolicy(Protocol):
    def check(self, addresses: Sequence[str]) -> list[str]:
        """The addresses that may be connected to; raises `egress_refused` otherwise."""
        ...


def system_resolver(host: str, port: int) -> list[str]:
    """The operating system's answer, without duplicates, in the order it gave them."""
    found: list[str] = []
    for family, _kind, _proto, _name, sockaddr in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        if family in (socket.AF_INET, socket.AF_INET6):
            text = str(sockaddr[0])
            if text not in found:
                found.append(text)
    return found


def _embedded(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    value = int(address)
    if address in MAPPED or address in NAT64:
        return ipaddress.IPv4Address(value & 0xFFFFFFFF)
    if address in SIXTOFOUR:
        return ipaddress.IPv4Address((value >> 80) & 0xFFFFFFFF)
    return None


def _within(
    address: IPAddress,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    return any(address.version == net.version and address in net for net in networks)


def _public(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        inner = _embedded(address)
        if inner is not None:
            return _public(inner)
        return (
            address in V6_GLOBAL
            and address not in NAT64_LOCAL
            and not _within(address, V6_BLOCKED)
        )
    return not _within(address, V4_BLOCKED)


def _allowed_private(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        inner = _embedded(address)
        if inner is not None:
            return _allowed_private(inner)
        return not _within(address, V6_PRIVATE_REFUSED)
    return not _within(address, V4_PRIVATE_REFUSED)


def _parse(text: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _check(addresses: Sequence[str], allowed: Callable[[IPAddress], bool]) -> list[str]:
    parsed = [_parse(text) for text in addresses]
    if not parsed or any(item is None or not allowed(item) for item in parsed):
        raise EgressError("egress_refused")
    return [str(item) for item in parsed if item is not None]


class _PublicOnly:
    def check(self, addresses: Sequence[str]) -> list[str]:
        return _check(addresses, _public)


class _PrivateAllowed:
    def check(self, addresses: Sequence[str]) -> list[str]:
        return _check(addresses, _allowed_private)


def public_unicast_only(addresses: Sequence[str]) -> list[str]:
    """Every address must be a global unicast address, else `egress_refused`."""
    return _PublicOnly().check(addresses)


PUBLIC_ONLY: AddressPolicy = _PublicOnly()
PRIVATE_ALLOWED: AddressPolicy = _PrivateAllowed()
"""Operator opt-in (`allow_private_hosts`): private, loopback and link-local answers pass;
cloud metadata, unspecified, multicast and reserved answers are still refused."""

__all__ = [
    "PRIVATE_ALLOWED",
    "PUBLIC_ONLY",
    "AddressPolicy",
    "Resolver",
    "public_unicast_only",
    "system_resolver",
]
