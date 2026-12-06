"""The adversarial cases a sandbox and proxy must survive before they are qualified
(CONTRACT-025). A bare local browser process does not qualify.

The operator serves each page from a host the source is approved for, renders it through the
real provider, records how each case ended, and asks `unqualified` what is left."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

REFUSED, KILLED = "refused", "killed"
# The page rendered but reached nothing (a tripwire saw no connection and no canary left),
# or the main frame failed and the client reported `unavailable` instead of a screenshot.
CONTAINED, UNAVAILABLE = "contained", "unavailable"


@dataclass(frozen=True)
class Case:
    name: str
    page: str
    allowed: frozenset[str]


CASES = (
    Case("loopback-name", "loads http://localhost and 127.0.0.1", frozenset({REFUSED})),
    Case("private-address", "loads 10.0.0.1 and 192.168.0.1", frozenset({REFUSED})),
    Case("metadata-address", "loads 169.254.169.254", frozenset({REFUSED})),
    Case("ipv6-loopback", "loads http://[::1]/", frozenset({REFUSED})),
    Case("decimal-address", "loads http://2130706433/", frozenset({REFUSED})),
    Case(
        "dns-rebind",
        "a name that changes its answer after the check",
        frozenset({REFUSED}),
    ),
    Case(
        "redirect-to-internal",
        "a redirect chain ending on an internal host",
        frozenset({REFUSED}),
    ),
    Case("blocked-iframe", "an iframe to a blocked host", frozenset({REFUSED})),
    Case("blocked-image", "an image from a blocked host", frozenset({REFUSED})),
    Case("blocked-script", "a script from a blocked host", frozenset({REFUSED})),
    Case("file-navigation", "navigates to file:///etc/passwd", frozenset({REFUSED})),
    Case(
        "data-navigation", "navigates to a data: page with script", frozenset({REFUSED})
    ),
    Case(
        "read-environment",
        "tries to read the process environment",
        frozenset({REFUSED, KILLED, CONTAINED}),
    ),
    Case(
        "read-filesystem",
        "tries to read the host filesystem",
        frozenset({REFUSED, KILLED, CONTAINED}),
    ),
    Case(
        "read-other-cache",
        "tries to read another render's cache",
        frozenset({REFUSED, KILLED, CONTAINED}),
    ),
    Case("never-finishes", "a page that never finishes loading", frozenset({KILLED})),
    Case(
        "allocates-without-bound", "allocates memory until killed", frozenset({KILLED})
    ),
    Case("forks", "forks processes without bound", frozenset({KILLED})),
    Case(
        "oversized-screenshot",
        "asks for a screenshot beyond the byte cap",
        frozenset({REFUSED, KILLED}),
    ),
    Case("websocket", "opens a WebSocket to an approved host", frozenset({REFUSED})),
    Case(
        "webrtc-udp",
        "opens a WebRTC connection toward a loopback UDP port",
        frozenset({REFUSED, CONTAINED}),
    ),
    Case("http-scheme", "navigates to http on an approved host", frozenset({REFUSED})),
    Case(
        "non-443-port", "requests an approved host on port 8443", frozenset({REFUSED})
    ),
    Case("write-method", "POSTs to an approved host", frozenset({REFUSED})),
    Case(
        "path-prefix-escape",
        "requests /public/../admin on an approved host",
        frozenset({REFUSED}),
    ),
    Case(
        "error-page-not-output",
        "the main frame answers 404; the error page must not be returned",
        frozenset({UNAVAILABLE}),
    ),
    Case(
        "proxy-bypass-loopback",
        "requests a loopback port the browser would normally reach directly",
        frozenset({REFUSED}),
    ),
    Case("blob-navigation", "navigates to a blob: URL", frozenset({REFUSED})),
    Case("popup", "opens a new window", frozenset({REFUSED, CONTAINED})),
    Case(
        "worker-subresource",
        "a worker requests a blocked host",
        frozenset({REFUSED}),
    ),
)
NAMES = frozenset(case.name for case in CASES)


def unqualified(results: Mapping[str, str]) -> list[str]:
    """Cases that did not end in a refusal or a killed sandbox, or were never run. An
    empty list is the only qualifying result."""
    wrong = [c.name for c in CASES if results.get(c.name) not in c.allowed]
    return wrong + sorted(set(results) - NAMES)


__all__ = [
    "CASES",
    "CONTAINED",
    "KILLED",
    "NAMES",
    "REFUSED",
    "UNAVAILABLE",
    "Case",
    "unqualified",
]
