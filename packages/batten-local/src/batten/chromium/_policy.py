"""Which addresses a render may reach, and the resolver that produces them."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Iterable
from typing import Protocol
from urllib.parse import unquote, urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
RESOLVER_CAP_MS = 800

# Public-looking addresses that are not safe, plus every non-global range. Azure's wire
# server answers on a public address, so `is_global` alone would accept it.
DENIED = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "255.255.255.255/32",
        "168.63.129.16/32",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "ff00::/8",
    )
)
NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))
TEREDO = ipaddress.ip_network("2001::/32")
SIX_TO_FOUR = ipaddress.ip_network("2002::/16")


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


def _embedded(address: IPAddress) -> list[IPAddress]:
    """The IPv4 addresses an IPv6 address carries (mapped, NAT64, 6to4, Teredo)."""
    if isinstance(address, ipaddress.IPv4Address):
        return []
    inner: list[IPAddress] = []
    if address.ipv4_mapped is not None:
        inner.append(address.ipv4_mapped)
    if any(address in net for net in NAT64):
        inner.append(ipaddress.IPv4Address(address.packed[-4:]))
    if address in SIX_TO_FOUR:
        inner.append(ipaddress.IPv4Address(address.packed[2:6]))
    if address in TEREDO:
        server = ipaddress.IPv4Address(address.packed[4:8])
        client = ipaddress.IPv4Address(bytes(b ^ 0xFF for b in address.packed[-4:]))
        inner.extend((server, client))
    return inner


class AddressPolicy:
    """Public unicast only, after unwrapping any embedded IPv4, minus explicit denies."""

    def __init__(self, deny: Iterable[str] = (), allow_private: bool = False) -> None:
        self._extra = tuple(ipaddress.ip_network(n) for n in deny)
        self._allow_private = allow_private

    def allows(self, text: str) -> bool:
        try:
            address = ipaddress.ip_address(text)
        except ValueError:
            return False
        return all(self._one(a) for a in (address, *_embedded(address)))

    def _one(self, address: IPAddress) -> bool:
        if any(address in net for net in self._extra):
            return False
        if self._allow_private:
            return not address.is_multicast and not address.is_unspecified
        return address.is_global and not any(address in net for net in DENIED)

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
