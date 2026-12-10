"""Replay the prepared Note/Task commands through the catalog Host."""

import hashlib
import sqlite3
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path

import pytest
from batten.contracts import (
    Actor,
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    SelectedCallSpec,
    SelectedRequestError,
    Selection,
)
from batten.d1 import D1Artifact, D1BatchAdapter, D1Route, GeneratedD1Execution
from batten.d1.migrations import (
    D1InstallationError,
    apply_prepared_d1_migration,
    inspect_prepared_d1,
    install_prepared_d1,
)
from batten.d1.writes import D1ReadWriteExecution, D1WriteArtifact, D1WriteRoute
from batten.runtime import create_host

FIXTURES = Path(__file__).with_name("fixtures")
SOURCE = "7535ca6ecc10dd439ef48679183d05f3a6d36d5c25f7e5d9514294952d38a087"
READ = "5dccbd61293ce421ec9836fc8cadd09e95a519b2a1702853fa164e35b4ae3167"
WRITE = "8272adcc55df6e0ea70dd8a63fc5dc030a859f6c83ea1b378e4025e3ba3e0f3d"
COMMAND = "update_note_payload"
JOIN = "tasks.join"
CALLER = Actor("fixture-alice")


class Primary:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db, self.calls, self.lose_reply = db, 0, False

    async def __call__(
        self, statements: Sequence[tuple[str, tuple[object, ...]]]
    ) -> Sequence[object]:
        self.calls += 1
        self.db.execute("BEGIN")
        with self.db:
            rows = [
                [dict(row) for row in self.db.execute(sql, values)]
                for sql, values in statements
            ]
        if self.lose_reply:
            self.lose_reply = False
            raise OSError("fixture response loss after commit")
        return rows


class Authority:
    allowed = True

    async def check(self, actor: Actor, operation: str) -> bool:
        return self.allowed and actor == CALLER


class Observations:
    def __init__(self) -> None:
        self.events: list[tuple[Actor, str, str, str, bool]] = []

    @asynccontextmanager
    async def scope(
        self, actor: Actor, operation: str, invocation: str
    ) -> AsyncGenerator[None]:
        yield

    async def capture(
        self, actor: Actor, operation: str, invocation: str, status: str, mutation: bool
    ) -> None:
        self.events.append((actor, operation, invocation, status, mutation))


def joined_input(module: str) -> dict[str, object]:
    return {
        "join": {
            "version": "umf.generated-read-call/3",
            "root": {"module": module, "record": "Task"},
            "join": {"module": module, "relationship": "TaskNote"},
            "selection": [
                {
                    "owner": {"module": module, "record": "Note"},
                    "fieldId": module + "/" + field,
                }
                for field in ("id", "amount", "payload")
            ],
            "where": None,
            "orders": [],
            "limit": 5,
            "terminal": "all",
        }
    }


def prepared_artifacts() -> tuple[D1Artifact, D1WriteArtifact]:
    assert (
        hashlib.sha256((FIXTURES / "source.umf.json").read_bytes()).hexdigest()
        == SOURCE
    )
    read = D1Artifact.load(FIXTURES / "read.json", READ)
    assert read.source_digest == SOURCE
    write = D1WriteArtifact.admit((FIXTURES / "write.json").read_bytes(), WRITE, read)
    return read, write


def page_cursor(outcome: OperationOutcome, *, has_next: bool) -> str:
    assert outcome.status == "succeeded"
    assert outcome.result["hasNextPage"] is has_next
    edges = outcome.result["edges"]
    assert isinstance(edges, list) and len(edges) == 1
    cursor = edges[0]["cursor"]
    assert isinstance(cursor, str) and cursor
    return cursor


async def test_note_connections_use_the_prepared_host_request_and_exact_source():
    read, _ = prepared_artifacts()
    consistency = "request-snapshot-1"
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        primary = Primary(db)
        await primary([(sql, ()) for sql in read.schema])
        await primary([
            (
                "INSERT INTO notes VALUES (?, ?, 1, 1005, 'visible')",
                (key, CALLER.subject),
            )
            for key in ("a", "b")
        ])
        execution = GeneratedD1Execution(
            D1BatchAdapter(primary),
            read,
            {"notes": D1Route("Note", "primary")},
            cursor_secret=bytes(range(32)),
        )
        services = HostServices(Authority(), Observations(), execution)
        applications = (
            ArtifactRef("note-task", READ),
            ArtifactRef("note-task", SOURCE),
        )
        for application in applications:
            host = create_host(
                HostConfig(
                    application,
                    (Operation("notes", False, ("connection",)),),
                    2,
                    5,
                    execution.capabilities(),
                ),
                services,
            )
            async with host:
                assert await host.admit(application)
                scope = await host.open_scope(
                    CALLER, "relay", api_digest="fixture-api", consistency=consistency
                )
                call = OperationCall("notes", {}, CALLER, scope=scope)
                selection = Selection("connection", ((read.module, "amount"),), first=1)
                if application.digest != SOURCE:
                    before = primary.calls
                    with pytest.raises(SelectedRequestError) as error:
                        async with host.open_selected_session(
                            scope,
                            consistency=consistency,
                            calls=(SelectedCallSpec(call, selection),),
                        ):
                            pytest.fail("target digest admitted as a source digest")
                    assert (error.value.status, primary.calls) == ("denied", before)
                    await host.close_scope(scope)
                    continue
                async with host.open_selected_session(
                    scope,
                    consistency=consistency,
                    calls=(SelectedCallSpec(call, selection),),
                ):
                    cursor = page_cursor(
                        await host.invoke(call, selection=selection), has_next=True
                    )
                next_scope = await host.open_scope(
                    CALLER,
                    "relay-next",
                    api_digest="fixture-api",
                    consistency=consistency,
                )
                second_call = replace(call, scope=next_scope)
                second = replace(selection, after=cursor)
                async with host.open_selected_session(
                    next_scope,
                    consistency=consistency,
                    calls=(SelectedCallSpec(second_call, second),),
                ):
                    assert (
                        page_cursor(
                            await host.invoke(second_call, selection=second),
                            has_next=False,
                        )
                        != cursor
                    )


async def test_prepared_note_task_write_join_recovery_and_authority():
    read, write = prepared_artifacts()
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        primary = Primary(db)
        await primary([(sql, ()) for sql in read.schema])
        await primary([
            (
                "INSERT INTO notes VALUES (?, ?, 1, 1005, 'initial')",
                ("a", CALLER.subject),
            ),
            ("INSERT INTO notes VALUES ('b', 'fixture-bob', 1, 1006, 'hidden')", ()),
            ("INSERT INTO tasks VALUES (?, ?, 'linked')", ("a", CALLER.subject)),
            ("INSERT INTO tasks VALUES (?, ?, 'linked')", ("b", CALLER.subject)),
        ])
        execution = D1ReadWriteExecution(
            D1BatchAdapter(primary),
            write,
            {"notes": D1Route("Note", "primary")},
            {COMMAND: D1WriteRoute("Note", "update")},
            cursor_secret=bytes(range(32)),
            joined_routes={JOIN: "TaskNote"},
        )
        await execution.writes.install()
        application = ArtifactRef("note-task", SOURCE)
        authority, audit = Authority(), Observations()
        host = create_host(
            HostConfig(
                application, (Operation(COMMAND, True), Operation(JOIN, False)), 4, 5
            ),
            HostServices(authority, audit, execution, ownership="owned"),
        )
        async with host:
            assert await host.admit(application)
            scope = await host.open_scope(CALLER, "fixture")
            key = "0123456789abcdef0123456789abcdef"
            call = OperationCall(
                COMMAND,
                {"id": {"string": "a"}, "payload": {"string": "updated"}},
                CALLER,
                key,
                scope=scope,
            )
            before = primary.calls
            assert (await host.invoke(replace(call, scope=None))).status == "denied"
            authority.allowed = False
            assert (await host.invoke(call)).status == "denied"
            assert primary.calls == before
            authority.allowed = True
            primary.lose_reply = True
            assert (await host.invoke(call)).status == "uncertain"
            receipt = await host.invoke(replace(call, phase="observe"))
            assert (receipt.status, receipt.invocation, receipt.result) == (
                "succeeded",
                key,
                {"affected": 1},
            )
            assert (await host.invoke(call)).result == receipt.result
            changed = replace(
                call, inputs={**call.inputs, "payload": {"string": "different"}}
            )
            assert (await host.invoke(changed)).code == "idempotency_conflict"
            other = replace(
                call, key="f" * 32, inputs={**call.inputs, "id": {"string": "b"}}
            )
            assert (await host.invoke(other)).result == {"affected": 0}
            joined = await host.invoke(
                OperationCall(JOIN, joined_input(read.module), CALLER, scope=scope)
            )
            assert joined.status == "succeeded"
            table = joined.result["table"]
            assert isinstance(table, dict)
            assert table["rows"] == [
                [1, {"string": "a"}, {"decimalToken": "10.05"}, {"string": "updated"}]
            ]
            assert (CALLER, COMMAND, key, "uncertain", True) in audit.events
            assert (CALLER, COMMAND, key, "succeeded", True) in audit.events
            await host.close_scope(scope)


async def test_prepared_migration_rolls_back_and_recovers_the_successor():
    read, _ = prepared_artifacts()
    successor = D1Artifact.load(
        FIXTURES / "successor.json",
        "67fe8240789f6a79348ea1f810eb59962d5dffa717437216eb75556b2383b7a2",
    )
    migration = (FIXTURES / "migration.json").read_bytes()
    expected_sha256 = "742fa52c4e7d3b0ebd39fb1e1365e0954de156568c0a517bffa8eeeace4552d4"
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        primary = Primary(db)
        database = D1BatchAdapter(primary)
        assert await install_prepared_d1(database, read) == read.head
        await primary([
            (
                "INSERT INTO notes VALUES ('a', 'fixture-alice', 1, 1005, 'preserve')",
                (),
            ),
            ("INSERT INTO tasks VALUES ('a', 'fixture-alice', 'linked')", ()),
            ("CREATE TABLE unexpected (id INTEGER)", ()),
        ])

        async def apply(predecessor: D1Artifact = read) -> str:
            return await apply_prepared_d1_migration(
                database,
                migration,
                expected_sha256=expected_sha256,
                predecessor=predecessor,
                successor=successor,
            )

        before = primary.calls
        with pytest.raises(D1InstallationError, match="endpoints"):
            await apply(successor)
        assert primary.calls == before
        with pytest.raises(sqlite3.IntegrityError):
            await apply()
        assert await inspect_prepared_d1(database, read) == read.head
        assert db.execute("SELECT payload FROM notes").fetchone()[0] == "preserve"
        await primary([("DROP TABLE unexpected", ())])
        primary.lose_reply = True
        with pytest.raises(OSError, match="response loss"):
            await apply()
        assert (
            await inspect_prepared_d1(D1BatchAdapter(Primary(db)), successor)
            == successor.head
        )
        row = db.execute(
            "SELECT amount, payload_v2, task_value FROM notes_v2 JOIN tasks ON id = task_id"
        ).fetchone()
        assert tuple(row) == (1005, "preserve", "linked")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError):
            await apply()
        assert await inspect_prepared_d1(database, successor) == successor.head
