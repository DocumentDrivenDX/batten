"""Synthetic Note/Task replay against the catalog Batten and Lintel wheels."""

import importlib.util
import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import ModuleType
from typing import Any, cast

from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.d1 import D1Artifact, D1BatchAdapter
from batten.d1.migrations import (
    apply_prepared_d1_migration,
    inspect_prepared_d1,
    install_prepared_d1,
)
from batten.d1.writes import D1WriteArtifact, D1WriteRoute, D1Writes
from batten.runtime import Host
from lintel.projection import AdmittedPreparedApi, TrustedPreparedRef, load_prepared_api
from starlette.requests import Request
from starlette.types import ASGIApp, Message

from .binding import D1PrimaryBatch
from .composition import request_application

PERSON = Actor("one")
UPDATE = "notes.update"
UPDATED_PAYLOAD = "written é's value"
QUERY = """
query Page($after: String) {
  notes(first: 1, after: $after) {
    edges { cursor node { amount payload } }
    pageInfo { hasNextPage }
  }
  tasks(first: 1) { edges { node { taskValue } } }
}
"""
JOIN = {
    "join": {
        "version": "umf.generated-read-call/3",
        "root": {"module": "demo", "record": "Task"},
        "join": {"module": "demo", "relationship": "TaskNote"},
        "selection": None,
        "where": None,
        "orders": [],
        "limit": None,
        "terminal": "all",
    }
}
BEFORE = (
    "SELECT rowid,* FROM notes ORDER BY id",
    "SELECT rowid,* FROM tasks ORDER BY task_id",
    "SELECT * FROM umf_d1_write_receipts ORDER BY key",
)
AFTER = (
    "SELECT rowid,id,owner,enabled,amount,payload_v2 AS payload FROM notes_v2 ORDER BY id",
    *BEFORE[1:],
    "PRAGMA foreign_key_check",
)
COMPILER_MODULES = (
    "umf_access",
    "umf_access_generated_executor",
    "umf_codegen",
    "umf_core",
    "umf_weft",
    "weft",
    "lintel_build",
    "py_mini_racer",
    "pg8000",
)


class FixtureAuthority:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, bool]] = []

    async def check(self, actor: Actor, operation: str) -> bool:
        return actor == PERSON

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.events.append((operation, status, mutation))

    async def resolve(self, request: Request) -> Actor:
        return PERSON


@dataclass(frozen=True)
class Replay:
    write: D1WriteArtifact
    successor: D1Artifact
    prepared: AdmittedPreparedApi
    migration: bytes
    migration_pin: str
    write_pin: str

    @classmethod
    def from_fixture(cls, fixture: ModuleType) -> "Replay":
        read = D1Artifact.admit(fixture.PAYLOAD, fixture.PIN)
        assert read.source_digest == fixture.SOURCE_PIN
        return cls(
            D1WriteArtifact.admit(fixture.WRITE, fixture.WRITE_PIN, read),
            D1Artifact.admit(fixture.FINAL, fixture.FINAL_PIN),
            load_prepared_api(fixture.API, TrustedPreparedRef(**fixture.TRUST)),
            fixture.MIGRATION,
            fixture.MIGRATION_PIN,
            fixture.WRITE_PIN,
        )

    def pins(self) -> dict[str, object]:
        assert all(importlib.util.find_spec(name) is None for name in COMPILER_MODULES)
        return {
            "compilerModulesAbsent": True,
            "sourceSha256": self.write.read.source_digest,
            "readSha256": self.write.read.digest,
            "writeSha256": self.write_pin,
            "apiDigest": self.prepared.api_digest,
            "migrationSha256": self.migration_pin,
        }

    async def setup(self, binding: object) -> dict[str, str]:
        primary = D1PrimaryBatch(binding)
        database = D1BatchAdapter(primary)
        head = await install_prepared_d1(database, self.write.read)
        await D1Writes(
            database, self.write, {UPDATE: D1WriteRoute("Note", "update")}
        ).install()
        await primary.admin((
            "INSERT INTO notes VALUES "
            "('a','one',0,12345678,'first'),('b','two',1,1,'hidden'),('c','one',1,-250,'third')",
            "INSERT INTO tasks VALUES ('a','one','task-a'),('b','one','task-b'),('c','two','task-c')",
        ))
        return {"head": head, "sourceSha256": self.write.read.source_digest}

    async def operations(self, binding: object) -> dict[str, object]:
        authority = FixtureAuthority()
        async with request_application(
            binding,
            self.write,
            self.prepared,
            authority.resolve,
            authority,
            authority,
            bytes(range(32)),
        ) as (app, host):
            await _exercise_operations(app, host, self.prepared.api_digest)
        assert authority.events.count((UPDATE, "succeeded", True)) == 4
        return {
            "joinRows": 1,
            "relayPages": 2,
            "relayReadback": True,
            "writeApplied": True,
            "observeRecovered": True,
            "invokeRetry": True,
            "ownerIsolation": True,
            "wrongApiRefused": True,
            "auditedWrites": 4,
        }

    async def forward(self, binding: object) -> dict[str, object]:
        primary = D1PrimaryBatch(binding)
        database = D1BatchAdapter(primary)
        before = await primary.admin(BEFORE)
        assert len(before[0]) == len(before[1]) == 3 and len(before[2]) == 2
        assert [row["payload"] for row in before[0]] == [
            UPDATED_PAYLOAD,
            "hidden",
            "third",
        ]

        async def lost_reply(
            statements: Sequence[tuple[str, tuple[object, ...]]],
        ) -> Sequence[object]:
            await primary(statements)
            raise TimeoutError("simulated response loss")

        await primary.admin(("CREATE TABLE qualification_drift (id INTEGER)",))
        try:
            await self._apply(database)
        except Exception:
            assert (
                await inspect_prepared_d1(database, self.write.read)
                == self.write.read.head
            )
            assert await primary.admin(BEFORE) == before
        else:
            raise AssertionError("D1 migration accepted schema drift")
        await primary.admin(("DROP TABLE qualification_drift",))
        try:
            await self._apply(D1BatchAdapter(lost_reply))
        except TimeoutError:
            head = await inspect_prepared_d1(database, self.successor)
        else:
            raise AssertionError("expected lost response after the D1 batch")
        assert await primary.admin(AFTER) == [*before, []]
        try:
            await self._apply(database)
        except Exception:
            assert await inspect_prepared_d1(database, self.successor) == head
            assert await primary.admin(AFTER) == [*before, []]
        else:
            raise AssertionError("D1 migration accepted a stale predecessor")
        return {
            "head": head,
            "retainedNotes": 3,
            "retainedTasks": 3,
            "retainedReceipts": 2,
            "foreignKeysValid": True,
            "recoveredLostReply": True,
            "staleReplayRefused": True,
            "rollbackVerified": True,
        }

    async def _apply(self, database: D1BatchAdapter) -> str:
        return await apply_prepared_d1_migration(
            database,
            self.migration,
            expected_sha256=self.migration_pin,
            predecessor=self.write.read,
            successor=self.successor,
        )


async def _invoke(
    host: Host,
    operation: str,
    inputs: Mapping[str, object],
    key: str | None = None,
    *,
    phase: str = "invoke",
) -> OperationOutcome:
    scope = await host.open_scope(PERSON, "qualification")
    try:
        return await host.invoke(
            OperationCall(operation, inputs, PERSON, key, phase, scope)
        )
    finally:
        await host.close_scope(scope)


async def _exercise_operations(app: ASGIApp, host: Host, api: str) -> None:
    joined = await _invoke(host, "tasks.join", JOIN)
    assert joined.status == "succeeded"
    table = joined.result["table"]
    assert isinstance(table, dict)
    rows = table["rows"]
    assert len(rows) == 1 and {"string": "task-a"} in rows[0]
    assert {"decimalToken": "123456.78"} in rows[0]

    first = (await _post(app, api, {"query": QUERY}))["data"]
    edge = first["notes"]["edges"][0]
    assert edge["node"] == {"amount": "123456.78", "payload": "first"}
    assert first["notes"]["pageInfo"]["hasNextPage"]
    assert first["tasks"]["edges"] == [{"node": {"taskValue": "task-a"}}]
    next_page = (
        await _post(app, api, {"query": QUERY, "variables": {"after": edge["cursor"]}})
    )["data"]
    assert next_page["notes"]["edges"][0]["node"] == {
        "amount": "-2.50",
        "payload": "third",
    }
    refused = await _post(app, "0" * 64, {"query": QUERY}, status=412)
    assert refused["errors"][0]["extensions"]["code"] == "API_MISMATCH"

    update = {"id": {"string": "a"}, "payload": {"string": UPDATED_PAYLOAD}}
    for phase in ("invoke", "observe", "invoke"):
        applied = await _invoke(host, UPDATE, update, "a" * 32, phase=phase)
        assert applied.status == "succeeded" and applied.result == {"affected": 1}
    foreign = {"id": {"string": "b"}, "payload": {"string": "forbidden"}}
    assert (await _invoke(host, UPDATE, foreign, "b" * 32)).result == {"affected": 0}
    readback = (await _post(app, api, {"query": QUERY}))["data"]
    assert readback["notes"]["edges"][0]["node"] == {
        "amount": "123456.78",
        "payload": UPDATED_PAYLOAD,
    }


async def _post(
    app: ASGIApp, api: str, body: Mapping[str, object], *, status: int = 200
) -> dict[str, Any]:
    messages: list[Message] = []
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {
            "type": "http.request",
            "body": json.dumps(body).encode(),
            "more_body": False,
        }

    async def send(message: Message) -> None:
        messages.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/graphql",
            "raw_path": b"/graphql",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"content-type", b"application/json"),
                (b"x-lintel-api", api.encode()),
            ],
        },
        receive,
        send,
    )
    response = json.loads(
        b"".join(message.get("body", b"") for message in messages[1:])
    )
    assert messages[0]["status"] == status, (messages[0]["status"], response)
    return cast(dict[str, Any], response)
