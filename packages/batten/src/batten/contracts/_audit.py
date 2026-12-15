"""Per-call facts an `Observations` provider may add to its frames (CONTRACT-001).

The facts travel in a context variable, so the `Observations` port keeps its signature and a
provider that ignores them still captures every call."""

from __future__ import annotations

import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

MAX_ATTRIBUTES = 8
_SLOT = re.compile(r"[a-z][a-z0-9_]{0,31}")
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")

Attribute = str | int | bool


@dataclass(eq=False)
class AuditFacts:
    """What the host knows about the current call beyond the capture arguments.

    `traceparent` is untrusted correlation and never identity. `trace` is the local
    `(trace id, span id)`, set by the provider when it opens the call's span."""

    attributes: Mapping[str, Attribute] = field(
        default_factory=lambda: dict[str, Attribute]()
    )
    omitted: tuple[str, ...] = ()
    code: str | None = None
    traceparent: tuple[str, str] | None = None
    trace: tuple[str, str] | None = None


_FACTS: ContextVar[AuditFacts | None] = ContextVar("batten_audit_facts", default=None)


def audit_facts() -> AuditFacts | None:
    return _FACTS.get()


@contextmanager
def audited(facts: AuditFacts) -> Generator[None]:
    token = _FACTS.set(facts)
    try:
        yield
    finally:
        _FACTS.reset(token)


@contextmanager
def correlated(traceparent: list[str]) -> Generator[None]:
    """Join the caller's trace for one request. Anything but one valid W3C header, with
    nonzero ids, is ignored and the host starts its own trace."""
    match = _TRACEPARENT.fullmatch(traceparent[0]) if len(traceparent) == 1 else None
    if match is None or not int(match[1], 16) or not int(match[2], 16):
        yield
        return
    with audited(AuditFacts(traceparent=(match[1], match[2]))):
        yield


def check_slots(slots: tuple[tuple[str, str], ...]) -> None:
    names = [name for name, _ in slots]
    if (
        len(slots) > MAX_ATTRIBUTES
        or len(set(names)) != len(names)
        or any(_SLOT.fullmatch(name) is None or not source for name, source in slots)
    ):
        raise ValueError("invalid audit attribute slots")
