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

METADATA = frozenset({
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("fd00:ec2::254"),
})
NAT64 = ipaddress.ip_network("64:ff9b::/96")
NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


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
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    if address in NAT64:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def _special(address: IPAddress) -> bool:
    return (
        address.is_unspecified
        or address.is_multicast
        or address.is_reserved
        or address.is_loopback
        or address.is_link_local
    )


def _public(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        inner = _embedded(address)
        if inner is not None:
            return _public(inner)
        if address in NAT64_LOCAL or address.is_site_local:
            return False
    return not _special(address) and not address.is_private and address.is_global


def _allowed_private(address: IPAddress) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        inner = _embedded(address)
        if inner is not None:
            return _allowed_private(inner)
    if address in METADATA or address.is_unspecified or address.is_multicast:
        return False
    return not address.is_reserved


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
