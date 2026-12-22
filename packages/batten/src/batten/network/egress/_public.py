"""The public-fetch connection's URL rule and rate counter (CONTRACT-029, "Public fetch")."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import TypeVar
from urllib.parse import urlsplit

from ._values import HOST, EgressError

T = TypeVar("T")
PRIVATE_PROBES = (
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
PUBLIC_HEADERS = frozenset({
    "accept",
    "accept-language",
    "user-agent",
    "if-none-match",
    "if-modified-since",
    "range",
})
PUBLIC_HEADER_LENGTH = 256
UNREACHABLE = frozenset({"egress_refused", "egress_failed"})
PATH = re.compile(r"^/(?!/)[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")


class FetchRate:
    """Fetches in the last minute for each public-fetch connection. One instance lives in the
    host binding, so the count spans invocations in that process; replicas count apart."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._seen: dict[str, list[float]] = {}

    def take(self, connection: str, per_minute: int) -> bool:
        now = self._clock()
        recent = [t for t in self._seen.get(connection, ()) if now - t < 60]
        allowed = len(recent) < per_minute
        if allowed:
            recent.append(now)
        self._seen[connection] = recent
        return allowed


def has_unsafe_chars(text: str) -> bool:
    return "\\" in text or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in text)


def public_url(url: str, name: str) -> tuple[str, str]:
    """The host and request target of a public fetch. Only `https`, a DNS name (never an
    address literal or user information) and port 443 are accepted."""
    if not isinstance(url, str) or len(url) > 8192 or has_unsafe_chars(url):
        raise EgressError("invalid_request", name)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise EgressError("invalid_request", name) from None
    host = parts.hostname or ""
    valid = (
        parts.scheme == "https"
        and "@" not in parts.netloc
        and port in (None, 443)
        and parts.netloc.lower() in (host, f"{host}:443")
        and HOST.fullmatch(host) is not None
        and not parts.fragment
    )
    target = parts.path or "/"
    if not valid or PATH.fullmatch(target) is None:
        raise EgressError("invalid_request", name)
    if parts.query:
        if not parts.query.isascii() or has_unsafe_chars(parts.query):
            raise EgressError("invalid_request", name)
        target += "?" + parts.query
    return host, target


def isolated_transport(transport: T) -> T | None:
    """The transport's own transport for public fetches (`isolated()`: separate pools), when
    it has one whose address policy refuses every kind of private answer."""
    isolated = getattr(transport, "isolated", None)
    if not callable(isolated):
        return None
    try:
        fetcher = isolated()
    except Exception:
        return None
    return fetcher if _public_only(fetcher) else None


def _public_only(transport: object) -> bool:
    """Whether the transport's address policy refuses private answers, tried on one of each
    kind; a local operator's `allow_private_hosts` must not reach arbitrary names."""
    check = getattr(getattr(transport, "address_policy", None), "check", None)
    if not callable(check):
        return False
    for probe in PRIVATE_PROBES:
        try:
            check([probe])
        except EgressError:
            continue
        except Exception:
            return False
        return False
    return True
