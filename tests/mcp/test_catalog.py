"""CONTRACT-039 catalog: declared apart from any agent, admitted against the operations."""

from __future__ import annotations

import copy

import pytest
from batten.contracts import Operation
from batten.mcp import CatalogError, McpServer, check_catalog, parse_catalog
from mcp_support import CATALOG, OPERATIONS, everyone


def changed(index: int, **entry: object) -> dict[str, object]:
    settings = copy.deepcopy(CATALOG)
    tools = settings["tools"]
    assert isinstance(tools, list)
    tools[index] = {**tools[index], **entry}
    return settings


def test_the_catalog_parses_with_the_agent_tool_entry_rules() -> None:
    catalog = parse_catalog(CATALOG)
    assert [t.name for t in catalog.tools] == ["list_notes", "read_note", "draft_note"]
    draft = catalog.tool("draft_note")
    assert draft is not None and (draft.destructive, draft.idempotent) == (False, True)
    check_catalog(catalog, OPERATIONS)


@pytest.mark.parametrize(
    ("settings", "detail"),
    [
        ({"tools": []}, "tools"),
        ({"tools": "x"}, "tools"),
        ({"tools": [], "agents": []}, "settings"),
        (changed(0, description=""), "description"),
        (changed(0, schema={"type": "string"}), "schema"),
        (
            changed(
                0,
                schema={"type": "object", "properties": {"actor": {"type": "string"}}},
            ),
            "schema",
        ),
        (changed(0, name="Bad-Name"), "name"),
        (changed(0, title=""), "title"),
        (changed(0, always_ask=True), "tools"),
        (changed(2, destructive="no"), "destructive"),
        (changed(1, name="list_notes"), "tools"),
        ({**CATALOG, "instructions": ""}, "instructions"),
    ],
)
def test_invalid_catalogs_are_refused_by_key(settings: object, detail: str) -> None:
    with pytest.raises(CatalogError) as raised:
        parse_catalog(settings)
    assert raised.value.code == "invalid_catalog" and raised.value.detail == detail


def test_admission_needs_declared_operations_and_hints_only_on_changes() -> None:
    with pytest.raises(CatalogError, match="invalid_catalog") as unknown:
        check_catalog(parse_catalog(CATALOG), OPERATIONS[:2])
    assert unknown.value.detail == "operation"
    hinted = parse_catalog(changed(0, destructive=False))
    with pytest.raises(CatalogError) as raised:
        McpServer(
            hinted,
            OPERATIONS,
            application="notes",
            name="n",
            version="1",
            permitted=everyone,
        )
    assert raised.value.detail == "hints"
    check_catalog(parse_catalog(CATALOG), (*OPERATIONS, Operation("other", True)))


def test_admission_refuses_a_person_only_operation() -> None:
    by_person = (*OPERATIONS[:2], Operation("draft_note", True, person_only=True))
    with pytest.raises(CatalogError, match="invalid_catalog") as raised:
        check_catalog(parse_catalog(CATALOG), by_person)
    assert raised.value.detail == "person_only"
