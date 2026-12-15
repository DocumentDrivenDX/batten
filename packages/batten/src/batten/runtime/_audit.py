"""The audit facts the host sets around each call (CONTRACT-001)."""

from __future__ import annotations

from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import replace

from batten.contracts import AuditFacts, Operation, audit_facts, audited

MAX_ATTRIBUTE_LENGTH = 128


def call_facts(slots: tuple[tuple[str, str], ...], inputs: object) -> AuditFacts:
    """Read the declared slots from a call's inputs. A value that is missing or not a
    short printable scalar is left out and its slot named in `omitted`."""
    values: dict[str, str | int | bool] = {}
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
    current = audit_facts()
    return AuditFacts(
        values,
        tuple(name for name, _ in slots if name not in values),
        traceparent=current.traceparent if current else None,
    )


@contextmanager
def outcome_code(code: str | None) -> Generator[None]:
    """The current facts with the outcome code of the one frame captured inside."""
    with audited(replace(audit_facts() or AuditFacts(), code=code)):
        yield


@contextmanager
def audit_call(operation: Operation | None, inputs: object) -> Generator[None]:
    """The facts of one call, for everything captured while it runs."""
    with audited(call_facts(operation.attributes if operation else (), inputs)):
        yield
