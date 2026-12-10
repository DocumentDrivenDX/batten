"""The D1 adapter's refusals: a drifted schema, and cursors bound to owner, record, artifact."""

import sqlite3
from collections.abc import Sequence
from contextlib import closing

import pytest
from batten.contracts import (
    ArtifactRef,
    HostConfig,
    HostServices,
    Operation,
    OperationCall,
    OperationOutcome,
    SelectedCallSpec,
    SelectedKey,
    SelectedRequestError,
    Selection,
)
from batten.d1 import D1Artifact, D1BatchAdapter, D1Route, GeneratedD1Execution
from batten.d1._values import _read_cursor, _write_cursor
from batten.d1.writes import D1ReadWriteExecution, D1WriteRoute
from batten.runtime import create_host

from .test_d1_host import (
    CALLER,
    COMMAND,
    FIXTURES,
    SOURCE,
    Authority,
    Observations,
    Primary,
    prepared_artifacts,
)

CONSISTENCY = "request-snapshot-1"
SECRET = bytes(range(32))
SUCCESSOR = "67fe8240789f6a79348ea1f810eb59962d5dffa717437216eb75556b2383b7a2"


async def seeded(db: sqlite3.Connection, read: D1Artifact) -> Primary:
    db.row_factory = sqlite3.Row
    primary = Primary(db)
    await primary([(sql, ()) for sql in read.schema])
    await primary([
        ("INSERT INTO notes VALUES (?, ?, 1, 1005, 'one')", ("a", CALLER.subject)),
        ("INSERT INTO notes VALUES (?, ?, 1, 1006, 'two')", ("b", CALLER.subject)),
    ])
    return primary


async def selected(
    read: D1Artifact, primary: Primary, selection: Selection
) -> OperationOutcome:
    execution = GeneratedD1Execution(
        D1BatchAdapter(primary),
        read,
        {"notes": D1Route("Note", "primary")},
        cursor_secret=SECRET,
    )
    application = ArtifactRef("note-task", SOURCE)
    host = create_host(
        HostConfig(
            application,
            (Operation("notes", False, ("get_many", "connection")),),
            2,
            5,
            execution.capabilities(),
        ),
        HostServices(Authority(), Observations(), execution),
    )
    async with host:
        assert await host.admit(application)
        scope = await host.open_scope(
            CALLER,
            "relay",
            api_digest="fixture-api",
            consistency=CONSISTENCY,
        )
        call = OperationCall("notes", {}, CALLER, scope=scope)
        try:
            planned = (
                None
                if selection.kind == "get_many"
                else (SelectedCallSpec(call, selection),)
            )
            async with host.open_selected_session(
                scope, consistency=CONSISTENCY, calls=planned
            ):
                return await host.invoke(call, selection=selection)
        except SelectedRequestError as error:
            return OperationOutcome(error.status, "", {}, error.code)


def key(read: D1Artifact, value: str) -> SelectedKey:
    return SelectedKey((read.module, "Note"), "primary", ({"string": value},))


def drift(db: sqlite3.Connection) -> None:
    """Any index on a guarded table changes the schema the guard pins."""
    db.execute("CREATE INDEX drifted ON notes (payload)")


async def test_get_many_returns_only_the_callers_rows_in_key_order() -> None:
    read, _ = prepared_artifacts()
    with closing(sqlite3.connect(":memory:")) as db:
        primary = await seeded(db, read)
        await primary([
            ("INSERT INTO notes VALUES ('c', 'fixture-bob', 1, 1, 'hidden')", ())
        ])
        selection = Selection(
            "get_many",
            ((read.module, "payload"),),
            keys=(key(read, "b"), key(read, "c"), key(read, "a")),
        )
        outcome = await selected(read, primary, selection)
    assert outcome.status == "succeeded"
    items = outcome.result["items"]
    assert isinstance(items, list)
    assert [item is None for item in items] == [False, True, False]


@pytest.mark.parametrize("kind", ["get_many", "connection"])
async def test_a_drifted_schema_refuses_reads_with_guard_failed(kind: str) -> None:
    read, _ = prepared_artifacts()
    fields = ((read.module, "payload"),)
    selection = (
        Selection("get_many", fields, keys=(key(read, "a"),))
        if kind == "get_many"
        else Selection("connection", fields, first=1)
    )
    with closing(sqlite3.connect(":memory:")) as db:
        primary = await seeded(db, read)
        assert (await selected(read, primary, selection)).status == "succeeded"
        drift(db)
        outcome = await selected(read, primary, selection)
    assert (outcome.status, outcome.code) == ("unavailable", "guard_failed")


async def test_a_drifted_schema_refuses_writes_and_changes_nothing() -> None:
    read, write = prepared_artifacts()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA foreign_keys = ON")
        primary = await seeded(db, read)
        execution = D1ReadWriteExecution(
            D1BatchAdapter(primary),
            write,
            {"notes": D1Route("Note", "primary")},
            {COMMAND: D1WriteRoute("Note", "update")},
            cursor_secret=SECRET,
        )
        await execution.writes.install()
        drift(db)
        application = ArtifactRef("note-task", SOURCE)
        host = create_host(
            HostConfig(application, (Operation(COMMAND, True),), 2, 5),
            HostServices(Authority(), Observations(), execution, ownership="owned"),
        )
        async with host:
            assert await host.admit(application)
            scope = await host.open_scope(CALLER, "fixture")
            outcome = await host.invoke(
                OperationCall(
                    COMMAND,
                    {"id": {"string": "a"}, "payload": {"string": "changed"}},
                    CALLER,
                    "0123456789abcdef0123456789abcdef",
                    scope=scope,
                )
            )
            await host.close_scope(scope)
        payload = db.execute("SELECT payload FROM notes WHERE id = 'a'").fetchone()
    assert (outcome.status, outcome.code) == ("unavailable", "schema_mismatch")
    assert payload[0] == "one"


def test_a_cursor_is_bound_to_its_owner_record_artifact_and_signature() -> None:
    read, _ = prepared_artifacts()
    other = D1Artifact.load(FIXTURES / "successor.json", SUCCESSOR)
    cursor = _write_cursor("a", SECRET, read, "Note", "fixture-alice")
    assert _read_cursor(cursor, SECRET, read, "Note", "fixture-alice") == "a"
    refused = [
        (cursor, SECRET, read, "Note", "fixture-bob"),  # another owner
        (cursor, SECRET, read, "Task", "fixture-alice"),  # another record
        (cursor, SECRET, other, "Note", "fixture-alice"),  # another artifact
        (cursor, bytes(32), read, "Note", "fixture-alice"),  # another secret
        (
            cursor[:-2] + ("AA" if cursor[-2:] != "AA" else "BB"),
            SECRET,
            read,
            "Note",
            "fixture-alice",
        ),
        (cursor[:-4], SECRET, read, "Note", "fixture-alice"),  # truncated
        ("not a cursor", SECRET, read, "Note", "fixture-alice"),
        ("x" * 5000, SECRET, read, "Note", "fixture-alice"),
    ]
    for args in refused:
        with pytest.raises(SelectedRequestError) as error:
            _read_cursor(*args)
        assert (error.value.status, error.value.code) == ("invalid", "invalid_cursor")


class WrongHead(Primary):
    """Answers the guard, the first statement of every read batch, with another head."""

    async def __call__(
        self, statements: Sequence[tuple[str, tuple[object, ...]]]
    ) -> Sequence[object]:
        rows = await super().__call__(statements)
        return [[{"head": "0" * 64}], *rows[1:]]


async def test_a_guard_that_reports_another_head_refuses_the_read() -> None:
    read, _ = prepared_artifacts()
    with closing(sqlite3.connect(":memory:")) as db:
        await seeded(db, read)
        wrong = WrongHead(db)
        selection = Selection("connection", ((read.module, "payload"),), first=1)
        outcome = await selected(read, wrong, selection)
    assert (outcome.status, outcome.code) == ("unavailable", "guard_failed")
