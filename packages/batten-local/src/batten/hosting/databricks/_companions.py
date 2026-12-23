"""The companions this start of the Databricks host has admitted (SD-023)."""

from __future__ import annotations

import hmac
import secrets
from collections.abc import Iterable, Mapping
from typing import Any

from batten.contracts import Actor
from batten.hosting.local.artifacts import (
    Companion,
    bind_companions,
    check_operations,
)


def bound_companions(
    declared: Mapping[str, frozenset[str]],
    operations: tuple[str, ...],
    env: Mapping[str, Any],
) -> tuple[Companion, ...]:
    """The companions the release declares and the approved environment binds."""
    check_operations(declared, operations)
    return bind_companions(declared, env.get("companions", []))


class StartedCompanions:
    """A companion is a service actor whose session is one start's id. It is never a person: no
    group, invitation or forwarded header admits it."""

    def __init__(self, bound: Iterable[Companion]) -> None:
        self._listed = {c.principal: c.operations for c in bound}
        self._started: dict[str, str] = {}

    def start(self, companion: str) -> Actor:
        subject = f"companion:{companion}"
        if subject not in self._listed:
            raise ValueError(f"companion {companion} is not bound")
        self._started[subject] = secrets.token_hex(16)
        return Actor(subject, session=self._started[subject], kind="service")

    def admitted(self, actor: Actor) -> bool:
        started = self._started.get(actor.subject)
        return (
            actor.kind == "service"
            and started is not None
            and actor.session is not None
            and hmac.compare_digest(actor.session.encode(), started.encode())
        )

    def may(self, actor: Actor, operation: str) -> bool:
        """Its release lists the operation. The caller checks its roles."""
        return self.admitted(actor) and operation in self._listed[actor.subject]
