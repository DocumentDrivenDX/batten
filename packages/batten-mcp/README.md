# Batten MCP server

`novirhyza-batten-mcp` offers an application's declared operations as MCP tools to an outside
agent acting as the signed-in person (CONTRACT-039). The official MCP Python SDK serves the
protocol, revision 2026-07-28, over stdio and stateless streamable HTTP; this package supplies:

- `parse_catalog`: the tool catalog (`batten.mcp/1`), declared apart from any agent.
- `McpServer`: each person is offered only the tools the host lets them call, and each call is
  one `Host.invoke` as that person, audited `via: mcp`.
- `serve_stdio` and `McpHttp`: the two transports.

It is the only batten package that imports the MCP SDK.
