"""CONTRACT-039 through the official MCP client, in process: discovery, per-person tools, and
tool calls through a real Host."""

from __future__ import annotations

import json
import re
from typing import cast

import mcp_types as types
import pytest
from batten.contracts import Actor, OperationCall, OperationOutcome
from batten.mcp import KEY_META, MCP_REVISION, McpServer, mcp_key, parse_catalog
from mcp.shared.exceptions import MCPError
from mcp_support import (
    CATALOG,
    OPERATIONS,
    Frames,
    Notes,
    connected,
    everyone,
    notes_host,
    notes_server,
)

ALEX = Actor("alex", "session-alex")


def text_of(result: types.CallToolResult) -> str:
    (content,) = result.content
    assert isinstance(content, types.TextContent)
    return content.text


async def refuse(call: OperationCall) -> OperationOutcome:
    raise AssertionError("no call")


async def test_the_client_discovers_the_current_revision_and_tools_only() -> None:
    async with connected(notes_server(), ALEX, refuse) as client:
        assert client.protocol_version == MCP_REVISION
        assert client.server_info is not None
        assert (client.server_info.name, client.server_info.version) == (
            "notes-mcp",
            "0.1.0",
        )
        assert client.instructions == "Fabricated notes for tests."
        capabilities = client.server_capabilities
        assert capabilities.tools is not None
        assert capabilities.resources is None and capabilities.prompts is None


async def test_tool_definitions_come_from_the_catalog_and_the_operation() -> None:
    async with connected(notes_server(), ALEX, refuse) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"list_notes", "read_note", "draft_note"}
    assert tools["list_notes"].title == "List notes"
    listing, draft = tools["list_notes"].annotations, tools["draft_note"].annotations
    assert listing is not None and draft is not None
    assert (listing.read_only_hint, listing.destructive_hint) == (True, None)
    assert listing.open_world_hint is False
    assert (draft.read_only_hint, draft.destructive_hint, draft.idempotent_hint) == (
        False,
        False,
        True,
    )
    assert tools["read_note"].input_schema["required"] == ["id"]


async def test_each_person_is_offered_only_the_tools_they_may_call() -> None:
    readers = {"alex": {"list_notes", "read_note"}}

    async def permitted(actor: Actor, operation: str) -> bool:
        if actor.subject == "error":
            raise RuntimeError("check failed")
        return operation in readers.get(actor.subject, set())

    server = notes_server(permitted)
    listed = {}
    for subject in ("alex", "casey", "error"):
        async with connected(server, Actor(subject, "s"), refuse) as client:
            listed[subject] = [t.name for t in (await client.list_tools()).tools]
    assert listed == {"alex": ["list_notes", "read_note"], "casey": [], "error": []}


async def test_a_read_runs_as_the_person_and_is_marked_mcp() -> None:
    notes, frames = Notes(), Frames()
    host = await notes_host(notes, frames, ["alex"])
    row = notes.add("alex", "Fabricated note")
    try:
        async with connected(notes_server(), ALEX, host.invoke_scoped) as client:
            result = await client.call_tool("read_note", {"id": row["id"]})
    finally:
        await host.aclose()
    assert result.is_error is False
    assert result.structured_content == {"row": row}
    assert json.loads(text_of(result)) == {"row": row}
    assert notes.calls[-1].actor == ALEX and notes.calls[-1].key is None
    marked = frames.of("read_note")
    assert marked and {(f.subject, f.via, f.client) for f in marked} == {
        ("alex", "mcp", "fabricated-client")
    }


async def test_a_change_with_a_client_key_is_applied_once() -> None:
    notes, frames = Notes(), Frames()
    host = await notes_host(notes, frames, ["alex"])
    meta = cast(types.RequestParamsMeta, {KEY_META: "draft-1"})
    try:
        async with connected(notes_server(), ALEX, host.invoke_scoped) as client:
            first = await client.call_tool("draft_note", {"title": "A"}, meta=meta)
            again = await client.call_tool("draft_note", {"title": "A"}, meta=meta)
            conflict = await client.call_tool("draft_note", {"title": "B"}, meta=meta)
    finally:
        await host.aclose()
    assert first.structured_content == again.structured_content
    assert len(notes.rows) == 1
    key = notes.calls[0].key
    assert key == mcp_key("notes", "alex", "draft-1")
    assert key is not None and re.fullmatch(r"[a-f0-9-]{32,36}", key)
    assert conflict.is_error is True
    assert conflict.structured_content == {"status": "invalid", "code": "key_conflict"}


async def test_keys_differ_by_person_and_a_change_without_one_gets_a_fresh_key() -> (
    None
):
    assert mcp_key("notes", "alex", "k") != mcp_key("notes", "blair", "k")
    notes, frames = Notes(), Frames()
    host = await notes_host(notes, frames, ["alex"])
    try:
        async with connected(notes_server(), ALEX, host.invoke_scoped) as client:
            await client.call_tool("draft_note", {"title": "A"})
            await client.call_tool("draft_note", {"title": "A"})
    finally:
        await host.aclose()
    first, second = (c.key for c in notes.calls)
    assert first and second and first != second


async def test_a_refusal_is_a_tool_error_naming_status_and_code() -> None:
    notes, frames = Notes(), Frames()
    host = await notes_host(notes, frames, ["alex", "blair"])
    theirs = notes.add("blair", "Not yours")
    try:
        async with connected(notes_server(), ALEX, host.invoke_scoped) as client:
            result = await client.call_tool("read_note", {"id": theirs["id"]})
    finally:
        await host.aclose()
    assert result.is_error is True
    assert text_of(result) == "denied: DENIED"
    assert result.structured_content == {"status": "denied", "code": "DENIED"}
    assert {f.via for f in frames.of("read_note")} == {"mcp"}


async def test_a_person_the_host_does_not_admit_is_denied_by_the_host() -> None:
    notes, frames = Notes(), Frames()
    host = await notes_host(notes, frames, ["alex"])
    try:
        async with connected(
            notes_server(), Actor("casey", "session-casey"), host.invoke_scoped
        ) as client:
            result = await client.call_tool("list_notes", {})
    finally:
        await host.aclose()
    assert result.is_error is True
    assert notes.calls == []
    assert {(f.subject, f.via) for f in frames.of("list_notes")} == {("casey", "mcp")}


async def test_invalid_arguments_and_keys_never_reach_the_host() -> None:
    async with connected(notes_server(), ALEX, refuse) as client:
        wrong = await client.call_tool("read_note", {"id": 3})
        extra = await client.call_tool("read_note", {"id": "x", "actor": "b"})
        bad_key = await client.call_tool(
            "draft_note",
            {"title": "A"},
            meta={KEY_META: ""},
        )
    assert all(r.is_error for r in (wrong, extra, bad_key))
    texts = [text_of(r) for r in (wrong, extra, bad_key)]
    assert texts == ["invalid_arguments", "invalid_arguments", "invalid_key"]


async def test_an_unknown_tool_is_a_protocol_error() -> None:
    async with connected(notes_server(), ALEX, refuse) as client:
        with pytest.raises(MCPError) as raised:
            await client.call_tool("nope", {})
    assert raised.value.error.code == -32602


async def test_an_invoke_that_raises_is_answered() -> None:
    async def broken(call: OperationCall) -> OperationOutcome:
        raise RuntimeError("transport lost")

    async with connected(notes_server(), ALEX, broken) as client:
        change = await client.call_tool("draft_note", {"title": "A"})
        read = await client.call_tool("list_notes", {})
    assert [r.is_error for r in (change, read)] == [True, True]
    assert [text_of(r) for r in (change, read)] == ["uncertain", "unavailable"]


async def test_uncertain_and_unavailable_outcomes_say_only_that() -> None:
    outcomes = iter((
        OperationOutcome("uncertain", "k", {}, "secret detail"),
        OperationOutcome("unavailable", "k", {}, "secret detail"),
    ))

    async def invoke(call: OperationCall) -> OperationOutcome:
        return next(outcomes)

    async with connected(notes_server(), ALEX, invoke) as client:
        results = [
            await client.call_tool("draft_note", {"title": "A"}) for _ in range(2)
        ]
    assert [text_of(r) for r in results] == ["uncertain", "unavailable"]
    assert all(r.is_error for r in results)


async def test_a_result_over_the_bound_is_refused() -> None:
    server = McpServer(
        parse_catalog(CATALOG),
        OPERATIONS,
        application="notes",
        name="notes-mcp",
        version="0.1.0",
        permitted=everyone,
        max_result_bytes=16,
    )

    async def invoke(call: OperationCall) -> OperationOutcome:
        return OperationOutcome("succeeded", "", {"rows": ["x" * 64]})

    async with connected(server, ALEX, invoke) as client:
        result = await client.call_tool("list_notes", {})
    assert result.is_error is True
    assert text_of(result) == "result_too_large"


async def test_a_request_with_no_person_is_refused() -> None:
    server = notes_server()

    async def bound(ctx: object, call: OperationCall) -> OperationOutcome:
        raise AssertionError("no call")

    from mcp import Client

    async with Client(server.sdk(lambda ctx: None, bound)) as client:
        with pytest.raises(MCPError) as raised:
            await client.list_tools()
    assert raised.value.error.message == "sign-in required"


@pytest.mark.parametrize(
    ("name", "version"), [("", "1"), ("notes mcp", "1"), ("notes", "")]
)
def test_server_identity_is_checked(name: str, version: str) -> None:
    with pytest.raises(ValueError):
        McpServer(
            parse_catalog(CATALOG),
            OPERATIONS,
            application="notes",
            name=name,
            version=version,
            permitted=everyone,
        )
