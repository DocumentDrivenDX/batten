---
ddx:
  id: CONTRACT-039
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: FEAT-002
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: ADR-003
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
---

# CONTRACT-039: Operations as MCP tools

**Contract ID**: CONTRACT-039
**Type**: module, `batten.mcp` (wheel `novirhyza-batten-mcp`, on the official MCP SDK `mcp`)
**Version**: 0.1.0; settings interface `batten.mcp/1`
**Related**: [CONTRACT-001](CONTRACT-001-public-host-api.md) (operations, audit frames),
[CONTRACT-032](CONTRACT-032-operations-as-model-tools.md) (operations as Tether tools),
[CONTRACT-033](CONTRACT-033-agent-sessions.md) (agent declaration),
[ADR-003](../adr/ADR-003-platform-wheel-distribution.md) (wheels)
**Status**: Accepted for slice 1, which is built: the catalog, the call path, and both transports
as library code on the official SDK. The local host serves stdio for a bundle; no host mounts
the HTTP transport yet ([Not built](#not-built)).

## Purpose

PRD FR-9 says every surface reaches the same declared operation through the same gate. An agent
outside the application, such as a coding assistant on a person's laptop, is one more surface.
It reaches the application through the Model Context Protocol, revision 2026-07-28
([MCP specification](https://modelcontextprotocol.io/specification/2026-07-28)).

This contract says how an application offers declared operations as MCP tools, and how an MCP
tool call becomes one `Host.invoke` as the signed-in person. The call is validated,
permission-checked, audited and idempotent exactly like a call from the browser or from an
agent session (CONTRACT-032).

## Scope and Boundaries

- **In scope:**
  - the tool catalog and its admission;
  - the protocol revision served, and what batten adds around the official SDK;
  - the call path, the idempotency key and the mapping of outcomes to tool results;
  - the stdio transport and the streamable HTTP transport;
  - the `via` and `client` facts on audit frames, for MCP and for Tether tools.
- **Out of scope:**
  - who the person is. A transport is given the person by the host that serves it: the local host
    signs a person in before it starts a stdio server, and on HTTP the host's own gate resolves the
    request (on the Databricks host, the Apps proxy and the request gate);
  - MCP authorization (OAuth protected-resource metadata, dynamic client registration). Sign-in
    belongs to the host; a client that cannot sign in uses a local bridge that holds the person's
    token;
  - the protocol itself: framing, `server/discover`, the request envelope, transport headers and
    JSON-RPC errors are the official SDK's;
  - resources, prompts, sampling, roots, elicitation, completion, logging, tasks, server-sent
    events and server-initiated requests;
  - the agent loop. Outside agents bring their own model; batten runs none for them.

## Normative Surface

### Tool catalog

Interface `{id: batten.mcp, version: '1'}`. Settings:

| Key | Rule |
| --- | --- |
| `tools` | 1 to 128 entries, names unique |
| `instructions` | optional text, 1 to 16384 characters, sent as the server's `instructions` |

An entry is a CONTRACT-032 tool entry, with the same rules for `operation`, `name`,
`description` and `schema`, plus:

| Key | Rule | Becomes |
| --- | --- | --- |
| `title` | optional, 1 to 80 characters | the tool's `title` |
| `destructive` | optional boolean; only on a tool whose operation changes data | `annotations.destructiveHint` |
| `idempotent` | optional boolean; only on a tool whose operation changes data | `annotations.idempotentHint` |

The catalog is declared apart from any agent workflow: it names no model, step limit, state or
approval mode, and `always_ask` is refused, because the server cannot ask anyone. The entry shape
is the agent's, so one operation is described the same way on both surfaces.

**Admission** (`check_catalog`, run when the server is built) refuses a catalog whose tool names an
undeclared operation or a person-only one (`Operation.person_only`, CONTRACT-037), and change
hints on a read-only tool. An act that needs the person's own presence is never offered to an
agent, as it is never a Tether tool. Every refusal is
`CatalogError("invalid_catalog")` with the offending key as `detail`, never a value.

**Definitions.** `tools/list` returns, for each entry:

| Field | Source |
| --- | --- |
| `name`, `title`, `description` | the entry |
| `inputSchema` | the entry's `schema`, verbatim |
| `annotations.readOnlyHint` | true when `Operation.mutation` is false |
| `annotations.destructiveHint` | for a change: the entry's `destructive`, default true (MCP's default) |
| `annotations.idempotentHint` | for a change: the entry's `idempotent`, default false |
| `annotations.openWorldHint` | false: a tool reaches only the application's own operation |

Hints are what the author declared. A client must not rely on them for safety; the host's
checks are what holds.

### Protocol

The official MCP Python SDK (`mcp`, pinned in the wheel) serves the protocol. `McpServer.sdk(person,
invoke)` builds its low-level `Server` with batten's two handlers, `tools/list` and `tools/call`;
the transports below run that server. Batten writes no framing, negotiation or transport code.

| Request | Answer |
| --- | --- |
| `server/discover` | the SDK's: `supportedVersions: ["2026-07-28"]`, `capabilities.tools`, `serverInfo`, and `instructions` when declared |
| `tools/list` | the definitions of the tools the request's person may call, in one page ([Who sees which tools](#who-sees-which-tools)) |
| `tools/call` | [Call path](#call-path) |
| a request on any revision but 2026-07-28, including a legacy `initialize` | error `-32022` (unsupported protocol version), with `data.supported: ["2026-07-28"]` |
| a request with no person | error `-32600`, `sign-in required` |

The server is stateless, as the revision has it: there is no handshake and no session. Each request
carries its revision, client name and capabilities in its own `_meta`, and runs as the person the
transport resolves for that request. The client's `io.modelcontextprotocol/clientInfo.name` is
kept for audit.

### Call path

1. The tool name must be in the catalog, else error `-32602`.
2. The arguments must be an object valid against the entry's schema, under the subset
   `batten.model` checks. Otherwise the result is a tool error `invalid_arguments` and nothing is
   invoked, so no frame is written (as CONTRACT-032 conformance 2).
3. The server builds

   ```text
   OperationCall(operation=<operation id>, inputs=<arguments>, actor=<request's person>, key=<key>)
   ```

   and calls the transport's `invoke` with it inside `surfaced("mcp", <client name>)`. The
   transports invoke `Host.invoke_scoped`, or on the embedded Databricks host
   `EmbeddedHost.invoke`. The host checks the person, validates the inputs against the
   operation's own declaration and writes its frames. The tool schema narrows; it never widens.
4. A tool never takes a person argument; the schema rules refuse `actor` and `scope`.

### Idempotency key

A read sends no key. A change sends one:

- When the client puts a key in the call's `_meta` under `batten/idempotency-key` (1 to 128
  printable characters), the host key is

  ```text
  uuid5(BATTEN_MCP_NAMESPACE, "<application>\nmcp\n<person>\n<client key>").hex
  ```

  `BATTEN_MCP_NAMESPACE` is `04254c54-58f0-48ec-a318-0e85eb0f5eb4`. A retry with the same key and
  inputs gets the recorded outcome and changes nothing; the same key with other inputs is
  refused `key_conflict` (CONTRACT-001 command identity). The person and the application are in
  the name, so a client cannot reach another person's outcome, nor a Tether tool's.
- A key that is not such a string is a tool error `invalid_key`, with nothing invoked.
- Without a client key, each call gets a fresh random key: the call is applied once, and a retry
  is a new call.

### Results

| `OperationOutcome` | Tool result |
| --- | --- |
| `succeeded` | `isError: false`; the result as compact JSON text, and as `structuredContent`. Over the server's `max_result_bytes` (default 1 MiB): tool error `result_too_large` |
| `denied`, `invalid`, `not_found`, `precondition_failed` | `isError: true`; text `<status>: <code>`, and `structuredContent: {status, code}`. No host detail |
| `uncertain`, or a change whose `invoke` raised | `isError: true`; text `uncertain` |
| `unavailable`, including a timeout, or a read whose `invoke` raised | `isError: true`; text `unavailable` |

### Who sees which tools

`McpServer` takes `permitted(actor, operation)`, the host's own check of whether a person may call
an operation (`Identity.check`; on a host built with `create_host`, `host.services.identity.check`).
`tools/list` asks it for each catalog tool, as the request's person, and lists only the tools it
allows. A check that raises or returns anything but `True` hides the tool. Listing is a courtesy,
not the control: a call to a hidden tool still goes to the host, which refuses it and writes the
refusal frame. A resource entitlement (CONTRACT-035) depends on the call's inputs, so a tool the
person may call on some resources is listed.

### Audit

`batten.contracts.AuditFacts` carries two more facts, set by the surface:

- `via`: the surface, `[a-z][a-z0-9_]{0,15}`. `mcp` for an MCP tool call; `tether` for a
  CONTRACT-032 tool call. A browser or operation-route call has none.
- `client`: the name the MCP client declares in the request's `clientInfo`, when it is 1 to 64 printable
  characters. It is the caller's own word, like `traceparent`, and never identity.

`surfaced(via, client)` sets both for every call made inside it, and `call_facts` carries them
into the facts of each call. The local host's frames carry `via` and `client` as top-level fields,
the call's span carries `batten.via`, and the OTLP copy of a frame carries `batten.via` and
`batten.client`. The durable record on PostgreSQL keeps the whole frame, so it keeps both with no
change to its table.

### stdio transport

`serve_stdio(server, actor, invoke)` runs the SDK's stdio transport on the process's own stdin and
stdout until stdin closes.

- One person per process: `actor` is set by the host before it starts, and nothing the client
  sends changes it.
- `invoke` is the host's (`Host.invoke_scoped`). Nothing else may write to stdout.

### Streamable HTTP transport

`McpHttp(server, person, invoke, hosts=..., origins=...)` is an ASGI app the application mounts
(for example at `/mcp`), after the host's gate, and runs inside `McpHttp.running()` from its
lifespan. It is the SDK's streamable HTTP transport in stateless mode, answering every request
with one JSON body and never with a stream.

| Request | Answer |
| --- | --- |
| `person(request)` is None | 401, error `-32600` `sign-in required` |
| `Host` header not in `hosts` | 421 |
| `Origin` present and not in `origins` | 403 |
| `GET` | 405: there is no stream to open |
| `Content-Type` not `application/json` | refused by the SDK (400 or 415) |
| body over `max_body_bytes` (default 1 MiB) | 413 |
| `Mcp-Method` or `MCP-Protocol-Version` missing or not matching the body | 400, from the SDK |
| a request | 200, `application/json`, no `Mcp-Session-Id` |

- `hosts` is required: the transport answers only the `Host` values the application names, which
  stops DNS rebinding. Served on a person's own machine it must listen on loopback
  (`127.0.0.1`) only, with `hosts` naming that address and port.
- No CORS headers are sent, on any response. A browser page on another origin cannot read an answer,
  and its preflight is not granted.
- Each request runs as the credential the gate resolved for that request; nothing is kept between
  requests, so any instance can answer any request.

## Trust and risks

**What each transport trusts.**

- *stdio.* The process serves the person the host signed in before it started, and nothing the
  client sends changes that. Anyone who can write to the process's stdin acts as that person, so
  the process must be started by that person, on their own machine, for the client they chose.
  The local host's sign-in is the development stand-in (fixture people); it is not
  authentication.
- *HTTP.* The person is whoever the host's gate resolved for the request. `McpHttp` adds no
  sign-in and must be mounted behind the gate. There are no sessions, so there is no session id to
  steal or replay. The `Host` check refuses any `Host` not in `hosts`, and a local server listens
  on loopback only. `origins` lists the browser origins allowed to call; a request with any other
  `Origin` is refused, which stops a web page in the person's browser from driving the server.
  No CORS headers are sent. A client that sends no `Origin` (not a browser) is not refused for
  that by `McpHttp`.
- *The local host's app.* The local wrapper (`batten.asgi.guarded`) refuses every request but
  `GET` that does not carry the host's own `Origin`, so it refuses MCP clients, which send none.
  The local host therefore serves MCP over stdio, not through its app.

**Prompt injection through results.** A tool result carries the application's data back to the
outside agent's model: text that people, imported documents or captured web pages put in the
application. Such text can hold instructions the model may follow, for example to call a tool
that changes data. Batten cannot tell data from instructions, and does not try. What holds is
this: the agent can do no more than the person may do through the declared operations, every call
goes through the host's checks and is recorded with `via: mcp`, and change hints are only hints.
An application should label untrusted text in its results as quoted data, keep tools that change
data narrow (for example, drafts that a person approves in the browser), and keep acts only a
person may take out of the catalog. The outside agent's client decides whether to ask the person
before a call; batten does not ask.

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Unknown or person-only operation, bad entry, hints on a read | catalog admission | `invalid_catalog` |
| Unknown tool | JSON-RPC error | `-32602` |
| Revision other than 2026-07-28, legacy `initialize` | JSON-RPC error | `-32022` |
| No person | JSON-RPC error (on HTTP, status 401) | `-32600` |
| Arguments fail the tool schema | tool error, no invoke | `invalid_arguments` |
| Client key not 1 to 128 printable characters | tool error, no invoke | `invalid_key` |
| Host refuses | tool error | `<status>: <code>` |
| Same client key, other inputs | tool error | `invalid: key_conflict` |

## Conformance

`tests/mcp` runs every case on a real `Host` with fabricated operations and people, through the
official SDK's own `mcp.Client`: in process, over HTTP in process and on a real socket, and over
stdio to a child process. CI runs them on every change, so interoperability with the official
client is tested on every run.

1. Discovery reports revision 2026-07-28 only, tools only and the declared instructions; a legacy
   `initialize` is refused `-32022` over HTTP and stdio (`test_server.py`, `test_http.py`,
   `test_stdio.py`).
2. Definitions equal the catalog entries, with annotations from the operation and the author's
   hints; a catalog naming a person-only operation is refused (`test_server.py`,
   `test_catalog.py`).
3. A read runs as the request's person with no key, and each of its frames says `via: mcp` and the
   client's name (`test_server.py`, `test_http.py`, `test_stdio.py`).
4. A change with a client key is applied once across a retry; the same key with other inputs is
   `key_conflict`; keys differ by person; a call without a key gets a fresh one (`test_server.py`).
5. A refusal is a tool error naming the status and code, with a frame marked `via: mcp`; a person
   the host does not admit is refused by the host (`test_server.py`, `test_stdio.py`).
6. Invalid arguments and keys never reach the host; an unknown tool is `-32602`; an `invoke` that
   raises is answered `uncertain` or `unavailable`; a result over the bound is
   `result_too_large` (`test_server.py`).
7. The HTTP refusals in the table hold: no person, a foreign `Host`, a foreign `Origin`, `GET`, a
   wrong content type and an oversized body; answers carry no session id and no CORS header
   (`test_http.py`).
8. `tools/list` offers each person only the tools the host's check allows, and none to a person
   it does not admit or whose check fails (`test_server.py`, `test_http.py`).
9. The local host serves a bundle's operations over stdio to the official client, and refuses
   `--mcp-catalog` beside `--operation` (`tests/local/test_local_mcp.py`, the stdio case on
   PostgreSQL in the nightly job, and `tests/local/test_local_mcp_arguments.py`, the refusal, on
   every change).
10. A Tether tool's call is marked `via: tether` (`tests/agent/test_operation_tools.py`), and a
   local frame carries `via`, `client` and `batten.via` on its span
   (`tests/local/test_audit_export.py`).

## Who needs it

An application whose people work with an outside agent and want it to act as them, and only
through the application's declared operations. The first is an authoring application that serves
its tool catalog to coding assistants over stdio in development and over HTTP on a Databricks App.

## Decisions

1. **The official MCP SDK serves the protocol, in its own wheel.** The owner chose the official
   SDK and the current revision, as ADR-003 planned: `batten.mcp` ships as
   `novirhyza-batten-mcp`, depending on `mcp`, so the SDK and its dependencies reach only the
   applications that serve MCP. Batten keeps what is its own: the catalog, who sees which tool,
   the call as the signed-in person, the key, the result mapping and the audit facts.
2. **Stateless, JSON only, 2026-07-28 only.** The revision needs no session, so none is kept and
   any instance can answer. A tool call is one host invoke with its own deadline, so there is
   nothing to stream. Earlier revisions are refused rather than served, so one revision's rules
   hold for every client.
3. **Keys come from the client.** MCP has no invocation id that survives a retry, so only the
   client can say two calls are the same; without its key a retry is a new call.
4. **`via` is a fact, not a slot.** Slots are the application's, taken from inputs, and capped at
   eight. The surface is the host's, so it is a fact of its own, beside `traceparent`.

## Not built

- The local host serves MCP over stdio for a bundle: `batten run BUNDLE --mcp-catalog FILE`
  signs in the fixture person, admits the bundle and starts `serve_stdio`. It needs the `mcp`
  extra of `novirhyza-batten-local`, which no host lock holds. The server's version is the
  first 12 characters of the bundle's artifact digest. The Databricks host mounts no
  `McpHttp`: an application can wire it from its own code today, for example by mounting
  `McpHttp` in its embedded host's app with the gate's `request.state.actor` as `person`,
  `EmbeddedHost.invoke` as `invoke` and the App's own host name in `hosts`. The `/mcp` route
  of the Databricks host is the next slice.
- One catalog for both surfaces: an agent's tools cannot yet name catalog entries, so an
  application that offers a tool through Tether and MCP declares the entry twice.

## Open Questions

1. Should the hosts serve MCP from a declaration (the `batten.mcp` settings in the release, with a
   local `mcp` command and a `/mcp` route on the Databricks host), or should an application keep
   wiring it from its own code? Recommendation: the host serves it from the declaration, as it
   serves the agent API, so the gate and the audit are the same in every application.
2. Should an agent's tools be able to name catalog entries, so one declaration serves both
   surfaces? Recommendation: yes, in the slice that wires the hosts; an agent entry that is a bare
   name refers to the catalog entry of that name.
