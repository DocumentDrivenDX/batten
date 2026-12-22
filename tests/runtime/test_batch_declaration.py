"""Declared batch commands without a database: the declaration, the answers and the gate."""

import pytest
from batten.capabilities import (
    BatchTablesBindingConfig,
    HostCapabilities,
    permission_drafts,
)
from batten.contracts import Actor, ArtifactRef, ExecutionScope
from batten.tables.batch import BatchTablesError, parse_batch_tables

DECLARED = {"batch_tables": {"writes": ["put_row"], "reads": ["list_rows"]}}
SCOPE = ExecutionScope(ArtifactRef("app", "d"), Actor("sam"), "req-1", 10**9, "lease")


class Gate:
    live = True

    def scope_active(self, scope):
        return self.live


class Capture:
    def __init__(self):
        self.frames = []

    async def capture(self, actor, operation, invocation, status, mutation):
        self.frames.append((actor.subject, operation, status))


class Port:
    def __init__(self, answer=None, operations=("put_row", "list_rows")):
        self.answer, self.calls = answer, []
        self.operations = frozenset(operations)

    async def execute(self, operation, inputs, *, key, mutation, cursor=None):
        self.calls.append((operation, key, mutation, cursor))
        return self.answer


def tables(port, gate=None, capture=None):
    caps = HostCapabilities(
        gate or Gate(),
        capture or Capture(),
        DECLARED,
        batch_tables=BatchTablesBindingConfig(port),
    )
    return caps.context(SCOPE).batch_tables()


def written(status="applied", durability="committed", counts=("1",)):
    effects = [{"integerToken": count} for count in counts]
    return {
        "table": {
            "status": status,
            "durability": durability,
            "receipt": {"effects": effects},
        }
    }


@pytest.mark.parametrize(
    "declared",
    [
        None,
        {},
        {"writes": []},
        {"writes": "put_row"},
        {"writes": ["a:b"]},
        {"writes": ["a"], "reads": ["a"]},
        {"writes": ["a"], "deletes": ["b"]},
    ],
)
def test_a_malformed_declaration_is_refused(declared):
    with pytest.raises(BatchTablesError, match="invalid_declaration"):
        parse_batch_tables(declared)


def test_the_host_refuses_a_declaration_its_provider_was_not_opened_with():
    for binding in (None, BatchTablesBindingConfig(Port(operations=("put_row",)))):
        with pytest.raises(BatchTablesError, match="capability_unavailable"):
            HostCapabilities(Gate(), Capture(), DECLARED, batch_tables=binding)


def test_an_application_that_declares_nothing_gets_nothing():
    caps = HostCapabilities(
        Gate(), Capture(), {}, batch_tables=BatchTablesBindingConfig(Port())
    )
    with pytest.raises(BatchTablesError, match="capability_unavailable"):
        caps.context(SCOPE).batch_tables()


async def test_a_write_reports_the_rows_it_changed_and_a_repeat_is_the_same():
    for status in ("applied", "recovered"):
        port = Port(written(status))
        assert await tables(port).write("put_row", {}, key="k-1") == 1
        assert port.calls == [("put_row", "k-1", True, None)]


async def test_a_read_pages():
    port = Port({"table": {"rows": [{"id": "a"}], "cursor": "next"}})
    found = await tables(port).read("list_rows", {}, cursor="here")
    assert (found.rows, found.cursor) == (({"id": "a"},), "next")
    assert port.calls == [("list_rows", None, False, "here")]


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({"error": {"code": "DENIED"}}, "denied"),
        ({"error": {"code": "CONFLICT"}}, "precondition_failed"),
        ({"error": {"code": "WRITE_OUTCOME_UNKNOWN"}}, "uncertain"),
        ({"error": {"code": "BUSY"}}, "uncertain"),
        ({}, "uncertain"),
        (written(durability="not-observed"), "uncertain"),
        (written(counts=("many",)), "uncertain"),
    ],
)
async def test_a_write_that_is_not_confirmed_is_an_error_and_recorded(answer, code):
    capture = Capture()
    with pytest.raises(BatchTablesError) as refused:
        await tables(Port(answer), capture=capture).write("put_row", {}, key="k-1")
    assert refused.value.code == code
    assert capture.frames == [
        ("sam", "tables:batch:put_row", "started"),
        ("sam", "tables:batch:put_row", code),
    ]


async def test_undeclared_and_wrong_kind_calls_are_refused_and_recorded():
    """A hook that catches the error cannot hide the refusal, and text that is not a command
    name never reaches the record."""
    port, capture = Port(written()), Capture()
    batch = tables(port, capture=capture)
    for refused in (
        batch.write("drop_rows", {}, key="k-1"),
        batch.write("list_rows", {}, key="k-1"),
        batch.read("put_row", {}),
        batch.read("sam@example.com said\nso", {}),
    ):
        with pytest.raises(BatchTablesError, match="undeclared_operation"):
            await refused
    assert port.calls == []
    assert capture.frames == [
        ("sam", f"tables:batch:{name}", "undeclared_operation")
        for name in ("drop_rows", "list_rows", "put_row", "-")
    ]


async def test_an_undeclared_call_stays_refused_when_it_cannot_be_recorded():
    class Broken(Capture):
        async def capture(self, actor, operation, invocation, status, mutation):
            raise OSError("disk full")

    port = Port(written())
    with pytest.raises(BatchTablesError, match="undeclared_operation"):
        await tables(port, capture=Broken()).write("drop_rows", {}, key="k-1")
    assert port.calls == []


async def test_a_write_without_a_key_is_invalid_and_recorded():
    port, capture = Port(written()), Capture()
    with pytest.raises(BatchTablesError) as refused:
        await tables(port, capture=capture).write("put_row", {}, key="")
    assert refused.value.code == "invalid"
    assert port.calls == []
    assert capture.frames[-1] == ("sam", "tables:batch:put_row", "invalid")


async def test_an_ended_call_never_reaches_the_provider():
    port, gate = Port(written()), Gate()
    batch = tables(port, gate)
    gate.live = False
    with pytest.raises(BatchTablesError, match="permission_denied"):
        await batch.write("put_row", {}, key="k-1")
    assert port.calls == []


def test_each_command_is_asked_for_by_name():
    assert [(d.key, dict(d.params), d.risk) for d in permission_drafts(DECLARED)] == [
        ("tables/batch/list_rows", {"access": "read"}, "data"),
        ("tables/batch/put_row", {"access": "write"}, "data"),
    ]
