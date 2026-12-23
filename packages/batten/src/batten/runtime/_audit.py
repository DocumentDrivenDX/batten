"""The audit facts the host sets around each call (CONTRACT-001)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

from batten.contracts import (
    AuditFacts,
    Operation,
    audit_facts,
    audited,
    call_facts,
    resource_id,
)


@contextmanager
def outcome_code(code: str | None) -> Generator[None]:
    """The current facts with the outcome code of the one frame captured inside."""
    with audited(replace(audit_facts() or AuditFacts(), code=code)):
        yield


@contextmanager
def audit_call(operation: Operation | None, inputs: object) -> Generator[None]:
    """The facts of one call, for everything captured while it runs."""
    with audited(_facts(operation, inputs)):
        yield


def _facts(operation: Operation | None, inputs: object) -> AuditFacts:
    facts = call_facts(operation.attributes if operation else (), inputs)
    resource = operation.resource if operation else None
    if resource is None:
        return facts
    named = call_facts((("resource_id", "id"),), {"id": resource_id(resource, inputs)})
    return replace(
        facts,
        attributes={
            **facts.attributes,
            "resource_kind": resource.kind,
            "resource_action": resource.action,
            **named.attributes,
        },
        omitted=(*facts.omitted, *named.omitted),
    )
