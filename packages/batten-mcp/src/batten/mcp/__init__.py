"""`batten.mcp/1`: declared operations as MCP tools over stdio and stateless streamable HTTP."""

from ._catalog import (
    CatalogError,
    McpTool,
    ToolCatalog,
    check_catalog,
    parse_catalog,
)
from ._http import McpHttp
from ._relay import relay_stdio
from ._server import (
    BATTEN_MCP_NAMESPACE,
    KEY_META,
    MCP_REVISION,
    McpServer,
    mcp_key,
)
from ._stdio import serve_stdio

__all__ = [
    "BATTEN_MCP_NAMESPACE",
    "KEY_META",
    "MCP_REVISION",
    "CatalogError",
    "McpHttp",
    "McpServer",
    "McpTool",
    "ToolCatalog",
    "check_catalog",
    "mcp_key",
    "parse_catalog",
    "relay_stdio",
    "serve_stdio",
]
