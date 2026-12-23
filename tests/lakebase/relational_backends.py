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
    reopen: Any
    stop: Any
    close: Any

    def actor(self, person: str) -> Actor:
        actor = self.identities.resolve(self.identities.login(person) or "")
        assert actor is not None
        return actor
