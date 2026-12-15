"""The audit facts the host sets around each call (CONTRACT-001)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

from batten.contracts import AuditFacts, Operation, audit_facts, audited, call_facts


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
