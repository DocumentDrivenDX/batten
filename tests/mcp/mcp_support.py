"""A real Host over fabricated notes, and the catalog the MCP tests serve.

The execution keeps the host's command identity: a repeated key returns the recorded outcome,
and the same key with other inputs is refused."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import mcp_types as types
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    audit_facts,
)
from batten.mcp import McpServer, parse_catalog
from batten.runtime import Host, create_host
from mcp import Client

Invoke = Callable[[OperationCall], Awaitable[OperationOutcome]]

ARTIFACT = ArtifactRef("notes", "0" * 64)
OPERATIONS = (
    Operation("list_notes", False),
    Operation("read_note", False),
    Operation("draft_note", True),
)
CATALOG: dict[str, object] = {
    "instructions": "Fabricated notes for tests.",
    "tools": [
        {
            "operation": "list_notes",
            "title": "List notes",
            "description": "List the notes you can see.",
            "schema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "operation": "read_note",
            "description": "Read one note by its id.",
            "schema": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
                "additionalProperties": False,
            },
        },
        {
            "operation": "draft_note",
            "description": "Draft a note of your own.",
            "destructive": False,
            "idempotent": True,
            "schema": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "additionalProperties": False,
            },
        },
    ],
}


@dataclass(frozen=True)
class Frame:
    subject: str
    operation: str
    status: str
    via: str | None
    client: str | None


@dataclass
class Frames:
    """`Observations` keeping each frame with the surface the facts name."""

    items: list[Frame] = field(default_factory=list)

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        facts = audit_facts()
        self.items.append(
            Frame(
                actor.subject,
                operation,
                status,
                facts.via if facts else None,
                facts.client if facts else None,
            )
        )

    def of(self, operation: str) -> list[Frame]:
        return [f for f in self.items if f.operation == operation]


class People:
    def __init__(self, subjects: Sequence[str]) -> None:
        self.subjects = set(subjects)

    async def check(self, actor: Actor, operation: str) -> bool:
        return actor.subject in self.subjects


class Notes:
    """`Execution` over fabricated notes; a person reads only their own."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, str]] = {}
        self.calls: list[OperationCall] = []
        self.recorded: dict[str, tuple[Mapping[str, object], OperationOutcome]] = {}

    async def prepare(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

    def add(self, owner: str, title: str) -> dict[str, str]:
        row = {"id": uuid.uuid4().hex, "owner": owner, "title": title}
        self.rows[row["id"]] = row
        return row

    async def invoke(self, call: OperationCall) -> OperationOutcome:
        self.calls.append(call)
        key = call.key or ""
        if call.key is not None and key in self.recorded:
            inputs, outcome = self.recorded[key]
            if dict(inputs) != dict(call.inputs):
                return OperationOutcome("invalid", key, {}, "key_conflict")
            return outcome
        outcome = self._apply(call)
        if call.key is not None:
            self.recorded[key] = (dict(call.inputs), outcome)
        return outcome

    def _apply(self, call: OperationCall) -> OperationOutcome:
        key, subject = call.key or "", call.actor.subject
        if call.operation == "list_notes":
            mine = [dict(r) for r in self.rows.values() if r["owner"] == subject]
            return OperationOutcome("succeeded", key, {"rows": mine})
        if call.operation == "read_note":
            row = self.rows.get(str(call.inputs.get("id")))
            if row is None or row["owner"] != subject:
                return OperationOutcome("denied", key, {}, "DENIED")
            return OperationOutcome("succeeded", key, {"row": dict(row)})
        row = self.add(subject, str(call.inputs["title"]))
        return OperationOutcome("succeeded", key, {"id": row["id"]})


async def notes_host(notes: Notes, frames: Frames, people: Sequence[str]) -> Host:
    host = create_host(
        HostConfig(ARTIFACT, OPERATIONS, 8, 10.0),
        HostServices(People(people), frames, notes),
    )
    await host.start()
    assert await host.admit(ARTIFACT)
    return host


async def everyone(actor: Actor, operation: str) -> bool:
    return True


def notes_server(
    permitted: Callable[[Actor, str], Awaitable[bool]] = everyone, **changes: object
) -> McpServer:
    settings = {**CATALOG, **changes}
    return McpServer(
        parse_catalog(settings),
        OPERATIONS,
        application="notes",
        name="notes-mcp",
        version="0.1.0",
        permitted=permitted,
    )


CLIENT = types.Implementation(name="fabricated-client", version="1.0")


def connected(server: McpServer, actor: Actor, invoke: Invoke) -> Client:
    """The official MCP client, in process, on the SDK server for `actor`."""

    async def bound(ctx: object, call: OperationCall) -> OperationOutcome:
        return await invoke(call)

    return Client(server.sdk(lambda ctx: actor, bound), client_info=CLIENT)
