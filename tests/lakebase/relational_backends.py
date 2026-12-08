"""A running `TablePort` backend and the people who can call it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from approval_desk.operations import ApprovalOperations
from batten.asgi import LocalIdentities
from batten.contracts import Actor


@dataclass
class Backend:
    name: str
    operations: ApprovalOperations
    identities: LocalIdentities
    tables: Any
    reopen: Any  # async () -> Backend sharing the same database
    stop: Any  # () -> None: the database becomes unreachable
    close: Any

    def actor(self, person: str) -> Actor:
        actor = self.identities.resolve(self.identities.login(person) or "")
        assert actor is not None
        return actor
