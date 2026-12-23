"""Per-call facts an `Observations` provider may add to its frames (CONTRACT-001).

The facts travel in a context variable, so the `Observations` port keeps its signature and a
provider that ignores them still captures every call."""

from __future__ import annotations

import re
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace

MAX_ATTRIBUTES = 8
MAX_ATTRIBUTE_LENGTH = 128
_SLOT = re.compile(r"[a-z][a-z0-9_]{0,31}")
_VIA = re.compile(r"[a-z][a-z0-9_]{0,15}")
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")

Attribute = str | int | bool
Slots = tuple[tuple[str, str], ...]


@dataclass(eq=False)
class AuditFacts:
    """What the host knows about the current call beyond the capture arguments.

    `traceparent` is untrusted correlation and never identity. `trace` is the local
    `(trace id, span id)`, set by the provider when it opens the call's span. `via` names the
    surface the call came through (`mcp`, `tether`) and `client` the name an MCP client
    declared for itself; both are set by the surface, and `client` is the caller's own word."""

    attributes: Mapping[str, Attribute] = field(
        default_factory=lambda: dict[str, Attribute]()
    )
    omitted: tuple[str, ...] = ()
    code: str | None = None
    traceparent: tuple[str, str] | None = None
    trace: tuple[str, str] | None = None
    via: str | None = None
    client: str | None = None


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


def add_attribute(name: str, value: Attribute) -> None:
    """Add one host-known attribute to the current call's facts, for the frames captured
    after it; outside a call it does nothing. It replaces a declared slot of the same name."""
    if _SLOT.fullmatch(name) is None:
        raise ValueError("invalid audit attribute name")
    facts = _FACTS.get()
    if facts is not None:
        facts.attributes = {**facts.attributes, name: value}


@contextmanager
def surfaced(via: str, client: str | None = None) -> Generator[None]:
    """Mark every call made inside as having come through `via`. A `client` that is not 1 to
    64 printable characters is left out."""
    if _VIA.fullmatch(via) is None:
        raise ValueError("invalid surface")
    named = client if client and len(client) <= 64 and client.isprintable() else None
    current = _FACTS.get() or AuditFacts()
    with audited(replace(current, via=via, client=named)):
        yield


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


def outgoing_traceparent() -> str | None:
    """The W3C header that names the current call's own span, for a request to another
    service. None outside a call, or when the provider opened no span."""
    facts = _FACTS.get()
    if facts is None or facts.trace is None:
        return None
    return f"00-{facts.trace[0]}-{facts.trace[1]}-01"


def call_facts(slots: Slots, inputs: object) -> AuditFacts:
    """Read the declared slots from a call's inputs. A value that is missing or not a
    short printable scalar is left out and its slot named in `omitted`."""
    values: dict[str, Attribute] = {}
    for name, source in slots:
        value = inputs.get(source) if isinstance(inputs, Mapping) else None
        if type(value) is bool or (type(value) is int and abs(value) < 2**63):
            values[name] = value
        elif (
            type(value) is str
            and 0 < len(value) <= MAX_ATTRIBUTE_LENGTH
            and value.isprintable()
        ):
            values[name] = value
    current = _FACTS.get()
    return AuditFacts(
        values,
        tuple(name for name, _ in slots if name not in values),
        traceparent=current.traceparent if current else None,
        via=current.via if current else None,
        client=current.client if current else None,
    )


def attribute_slots(declared: object) -> Slots:
    """Slots from their declared JSON form, `{"<slot>": "<source field>"}`."""
    if not isinstance(declared, Mapping) or not all(
        isinstance(source, str) for source in declared.values()
    ):
        raise ValueError("invalid audit attribute slots")
    slots = tuple((str(name), str(source)) for name, source in declared.items())
    check_slots(slots)
    return slots


def check_slots(slots: Slots) -> None:
    names = [name for name, _ in slots]
    if (
        len(slots) > MAX_ATTRIBUTES
        or len(set(names)) != len(names)
        or any(_SLOT.fullmatch(name) is None or not source for name, source in slots)
    ):
        raise ValueError("invalid audit attribute slots")
