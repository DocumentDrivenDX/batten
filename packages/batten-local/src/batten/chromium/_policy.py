"""Which addresses a render may reach, and the resolver that produces them."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from typing import Protocol
from urllib.parse import unquote, urlsplit

from batten.network.egress import EgressError
from batten.network.egress.address import PRIVATE_ALLOWED, PUBLIC_ONLY

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
RESOLVER_CAP_MS = 800

# Public-looking addresses the egress rule accepts but a render must still refuse.
EXTRA_DENIED = (ipaddress.ip_network("168.63.129.16/32"),)
NAT64 = ipaddress.ip_network("64:ff9b::/96")
SIXTOFOUR = ipaddress.ip_network("2002::/16")


class Resolver(Protocol):
    """Resolve a name to addresses. One call per tunnel; the answer is never cached."""

    async def resolve(self, host: str) -> list[str]: ...


class SystemResolver:
    """`getaddrinfo` on the running loop, capped below the default refusal floor."""

    def __init__(self, cap_ms: int = RESOLVER_CAP_MS) -> None:
        self.cap_ms = cap_ms

    async def resolve(self, host: str) -> list[str]:
        loop = asyncio.get_running_loop()
        found = await asyncio.wait_for(
            loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM), self.cap_ms / 1000
        )
        return list(dict.fromkeys(str(entry[4][0]) for entry in found))


def _inner(address: IPAddress) -> IPAddress:
    """The IPv4 an IPv4-mapped (`::ffff:0:0/96`), 6to4 (`2002::/16`) or well-known NAT64
    (`64:ff9b::/96`) IPv6 address carries, else the address itself.

    Site-specific NAT64 translation prefixes cannot be inferred from an IPv6 address and
    must be blocked with operator deny entries or deployment network controls."""
    if not isinstance(address, ipaddress.IPv6Address):
        return address
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address in NAT64:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    if address in SIXTOFOUR:
        return ipaddress.IPv4Address((int(address) >> 80) & 0xFFFFFFFF)
    return address


class AddressPolicy:
    """The egress rule (`batten.network.egress.address`: public unicast only, embedded IPv4
    unwrapped for IPv4-mapped, 6to4 and well-known NAT64 `64:ff9b::/96`) plus the Azure wire
    server and the operator's own deny list. Site-specific NAT64 translation prefixes need
    operator deny entries or deployment network controls. One implementation of the address
    rule; this adds only what a browser must refuse beyond it."""

    def __init__(self, deny: Iterable[str] = (), allow_private: bool = False) -> None:
        self._extra = EXTRA_DENIED + tuple(ipaddress.ip_network(n) for n in deny)
        self._rule = PRIVATE_ALLOWED if allow_private else PUBLIC_ONLY

    def allows(self, text: str) -> bool:
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            return False
        inner = _inner(address)
        if any(address in n or inner in n for n in self._extra):
            return False
        try:
            self._rule.check([text])
        except EgressError:
            return False
        return True

    def all_allowed(self, answers: Iterable[str]) -> bool:
        listed = list(answers)
        return bool(listed) and all(self.allows(a) for a in listed)


METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
INNER_SCHEMES = frozenset({"about"})


def _segments(path: str) -> list[str] | None:
    """Percent-decode once and resolve dot segments; None when the path hides a separator."""
    lowered = path.lower()
    if any(bad in lowered for bad in ("%2f", "%5c", "%00", "\\")):
        return None
    out: list[str] = []
    for part in unquote(path).split("/")[1:]:
        if part == "..":
            if out:
                out.pop()
        elif part != ".":
            out.append(part)
    return out


class RequestPolicy:
    """The interceptor's rule for one request: https, a safe method, port 443, an approved
    host, a path at or under that host's prefix, and within the request budget."""

    def __init__(self, hosts: Iterable[str], budget: int) -> None:
        self._prefixes: dict[str, list[str]] = {}
        for entry in hosts:
            host, slash, rest = entry.partition("/")
            self._prefixes[host] = [p for p in rest.split("/") if p] if slash else []
        self._budget = budget
        self.seen = 0

    def allows(self, url: str, method: str) -> bool:
        self.seen += 1
        if self.seen > self._budget or method not in METHODS:
            return False
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return False
        host = parts.hostname or ""
        if parts.scheme != "https" or port not in (None, 443) or parts.username:
            return False
        if parts.password is not None or host not in self._prefixes:
            return False
        segments = _segments(parts.path or "/")
        prefix = self._prefixes[host]
        return segments is not None and segments[: len(prefix)] == prefix
