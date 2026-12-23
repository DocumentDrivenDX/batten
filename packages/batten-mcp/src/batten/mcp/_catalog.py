"""The MCP tool catalog (CONTRACT-039): declared operations offered to outside agents.

A catalog is declared apart from any agent workflow. Each entry has the shape of an agent's
tool entry (CONTRACT-032), so one operation is described the same way on both surfaces.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from batten.agent import AgentError, ToolEntry, parse_tool_entry
from batten.contracts import Operation

MAX_TOOLS = 128
MAX_TITLE = 80
MAX_INSTRUCTIONS = 16_384
CATALOG_KEYS = frozenset({"tools", "instructions"})
ENTRY_KEYS = frozenset({
    "operation",
    "name",
    "title",
    "description",
    "schema",
    "destructive",
    "idempotent",
})


class CatalogError(Exception):
    """`invalid_catalog`; `detail` names a key, never a value."""

    def __init__(self, detail: str) -> None:
        super().__init__("invalid_catalog")
        self.code, self.detail = "invalid_catalog", detail


@dataclass(frozen=True)
class McpTool:
    """One catalog entry. `destructive` and `idempotent` are the author's hints for a tool
    whose operation changes data; a read-only tool carries neither."""

    entry: ToolEntry
    title: str | None = None
    destructive: bool | None = None
    idempotent: bool | None = None

    @property
    def name(self) -> str:
        return self.entry.name


@dataclass(frozen=True)
class ToolCatalog:
    tools: tuple[McpTool, ...]
    instructions: str | None = None

    def tool(self, name: str) -> McpTool | None:
        return next((t for t in self.tools if t.name == name), None)


def _hint(item: Mapping[str, object], key: str) -> bool | None:
    value = item.get(key)
    if value is not None and not isinstance(value, bool):
        raise CatalogError(key)
    return value


def _entry(item: object) -> McpTool:
    if not isinstance(item, Mapping) or not set(item) <= ENTRY_KEYS:
        raise CatalogError("tools")
    title = item.get("title")
    if title is not None and (
        not isinstance(title, str) or not 1 <= len(title) <= MAX_TITLE
    ):
        raise CatalogError("title")
    base = {
        k: v
        for k, v in item.items()
        if k in {"operation", "name", "description", "schema"}
    }
    try:
        entry = parse_tool_entry(base)
    except AgentError as error:
        raise CatalogError(error.detail) from None
    return McpTool(entry, title, _hint(item, "destructive"), _hint(item, "idempotent"))


def parse_catalog(settings: object) -> ToolCatalog:
    """Validate the `batten.mcp/1` settings object, `{"tools": [...], "instructions"?}`."""
    if not isinstance(settings, Mapping) or not set(settings) <= CATALOG_KEYS:
        raise CatalogError("settings")
    items = settings.get("tools")
    if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        raise CatalogError("tools")
    tools = tuple(_entry(item) for item in items)
    if not 1 <= len(tools) <= MAX_TOOLS or len({t.name for t in tools}) != len(tools):
        raise CatalogError("tools")
    instructions = settings.get("instructions")
    if instructions is not None and (
        not isinstance(instructions, str)
        or not 1 <= len(instructions) <= MAX_INSTRUCTIONS
    ):
        raise CatalogError("instructions")
    return ToolCatalog(tools, instructions)


def check_catalog(catalog: ToolCatalog, operations: Collection[Operation]) -> None:
    """Admission: every tool names a declared operation that is not person-only, and only a
    tool whose operation changes data carries the change hints."""
    by_id = {op.id: op for op in operations}
    for tool in catalog.tools:
        operation = by_id.get(tool.entry.operation)
        if operation is None:
            raise CatalogError("operation")
        if operation.person_only:
            raise CatalogError("person_only")
        if not operation.mutation and (
            tool.destructive is not None or tool.idempotent is not None
        ):
            raise CatalogError("hints")
