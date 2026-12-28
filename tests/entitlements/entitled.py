"""A neutral application for the entitlement tests: an `item` belongs to a `workspace`.

Everything is in memory, and what a person may read is a set, so a test says exactly what the
record holds and who can see it."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncGenerator, Callable, Collection, Sequence
from contextlib import asynccontextmanager
from datetime import datetime

from batten.contracts import (
    Actor,
    ArtifactRef,
    AuditFacts,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    Resource,
    audit_facts,
)
from batten.entitlements import (
    PERSON_ID,
    EntitlementRow,
    EntitlementSource,
    parse_entitlements,
)
from batten.runtime import Host

ARTIFACT = ArtifactRef("neutral", "digest")
KEY = "0123456789abcdef0123456789abcdef"
ADA = Actor("ada", "session-1")
SETTINGS = {
    "kinds": [
        {"id": "workspace"},
        {"id": "item", "parent": "workspace", "resolve": "locate"},
    ],
    "actions": ["read", "change"],
}
OPERATIONS = (
    Operation("locate", False),
    Operation("change", True, resource=Resource("item", "item", "change")),
    Operation("free", False),
)


def person_id(login: str) -> str:
    """The permanent id a fabricated login stands for in these tests."""
    return "workspace-user:" + str(
        int.from_bytes(hashlib.sha256(login.encode()).digest()[:4])
    )


def row(
    subject: str,
    kind: str,
    id: str,
    effect: str = "allow",
    *,
    action: str = "change",
    group: bool = False,
    expires_at: datetime | None = None,
) -> EntitlementRow:
    subject_kind = "group" if group else "person"
    named = subject if group or PERSON_ID.fullmatch(subject) else person_id(subject)
    return EntitlementRow(subject_kind, named, action, kind, id, effect, expires_at)


class Application:
    """The records, the entitlement rows, and every call that reached the provider."""

    def __init__(self, *rows: EntitlementRow) -> None:
        self.rows: list[EntitlementRow] = list(rows)
        self.parents: dict[str, object] = {"one": "A", "two": "B", "loose": None}
        self.hidden: set[tuple[str, str]] = set()
        self.groups: dict[str, set[str] | None] = {}
        self.denied: set[str] = set()
        self.ran: list[OperationCall] = []
        self.resolved: list[tuple[str, object]] = []
        self.frames: list[tuple[str, str, AuditFacts]] = []
        self.rows_error: Exception | None = None
        self.answer: OperationOutcome | None = None
        self.on_locate: Callable[[], None] | None = None
        self.invited: dict[str, str] = {}
        self.unknown: set[str] = set()

    async def check(self, actor: Actor, operation: str) -> bool:
        return operation not in self.denied

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        facts = audit_facts()
        assert facts is not None
        self.frames.append((operation, status, facts))

    async def prepare(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        if call.operation != "locate":
            self.ran.append(call)
            return OperationOutcome("succeeded", call.key or "", {})
        if self.on_locate is not None:
            self.on_locate()
        id = call.inputs["id"]
        self.resolved.append((call.actor.subject, id))
        if self.answer is not None:
            return self.answer
        if id not in self.parents or (call.actor.subject, str(id)) in self.hidden:
            return OperationOutcome("not_found", "", {}, "not_found")
        return OperationOutcome(
            "succeeded", "", {"id": id, "parent_id": self.parents[str(id)]}
        )

    async def read(
        self, subjects: Collection[str], ids: Collection[str]
    ) -> Sequence[EntitlementRow]:
        if self.rows_error is not None:
            raise self.rows_error
        return self.rows  # more than was asked for: the decision must not rely on less

    def source(self, settings: object = SETTINGS) -> EntitlementSource:
        return EntitlementSource(
            parse_entitlements(settings),
            self.read,
            lambda actor: self.groups.get(actor.subject, set()),
            self.person,
        )

    def person(self, actor: Actor) -> str | None:
        """The id a person's rows name: `invited` maps a sign-in to an invitation's id."""
        if actor.subject in self.unknown:
            return None
        return self.invited.get(actor.subject) or person_id(actor.subject)

    @asynccontextmanager
    async def host(self, max_concurrency: int = 4) -> AsyncGenerator[Host]:
        config = HostConfig(ARTIFACT, OPERATIONS, max_concurrency, 5.0)
        services = HostServices(self, self, self)
        async with Host(config, services, self.source()) as host:
            assert await host.admit(ARTIFACT)
            yield host

    def refusals(self) -> list[tuple[str, str, str | None]]:
        return [
            (operation, status, facts.code)
            for operation, status, facts in self.frames
            if operation != "locate"
        ]


def change(item: object = "one", actor: Actor = ADA, **inputs: object) -> OperationCall:
    return OperationCall("change", {"item": item, **inputs}, actor, KEY)
