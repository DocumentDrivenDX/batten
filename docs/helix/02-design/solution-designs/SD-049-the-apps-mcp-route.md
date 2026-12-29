---
ddx:
  id: SD-049
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-039
      kind: informed_by
    - id: ADR-027
      kind: informed_by
    - id: SD-046
      kind: informed_by
    - id: SD-042
      kind: informed_by
    - id: SD-044
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: ADR-025
      kind: informed_by
---

# SD-049: The `/mcp` route of a Databricks App

**Status**: Accepted by the owner, 2026-12-29 (item 176), with the three answers below. Nothing here is
built. It edits no ADR and no CONTRACT, and **accepting it does not make any of the sentence changes that
section 6 lists in CONTRACT-039, ADR-027 and ADR-024.** Each needs the owner's word when the build slice
that causes it comes (section 8), and is made in that slice's pull request.

**The owner's decisions, 2026-12-29.**
1. **Yes:** one MCP call carries at most about 6 MiB of file (8 MiB of text), not 12 MiB. The host's input
   cap wins. A later upload route can carry bigger files.
2. **Yes:** the Apps platform drops the `Authorization` header from every request before the application
   sees it, not only from `/mcp`.
3. **Yes:** the Databricks host takes an optional `max_operation_seconds` from the deployment. The default
   is none, so 30 seconds holds until a deployment sets it.

Section 6 lists every sentence the route would change, with proposed wording. It reads Batten at `1fbdce26` (main), which has the MCP library (#302), ADR-027
(#309), SD-046 (accepted 2026-12-28) and its slice 1a (#362: the bridge command, the `AppsProxy` stand-in).
It does not depend on SD-038, SD-039 or SD-040 (held proposals). A host outside Databricks is SD-047's
later record, not this one.

**In one sentence:** the Databricks host answers `POST /mcp` itself, for every application whose
deployment pins an MCP catalog, as the person the Apps proxy and the existing gate already resolved, with
the same grant check as an operation, and with a call timeout that the host's own deadline already half
provides.

**Scope and stated limits.** The route serves a person who reaches the App through the Apps proxy: from
the browser's sign-in, or through the SD-046 bridge with a workspace CLI sign-in. **Unattended use is not
covered.** A scheduled run or a job has no person; a job's identity is a batch actor
([SD-044](SD-044-a-declared-job-starts-in-the-locked-environment-on-serverless.md)), and `/mcp` serves
people only. Nothing in this record lets a caller without a person in, and an unattended MCP client is
neither designed nor promised here. A host outside Databricks is not covered either.

## 1. The question

[SD-046](SD-046-a-local-bridge-to-an-apps-mcp-server.md) section 6 and section 7 (R3) say that the bridge
posts to the App's `/mcp` path, that no record designs that route, and that "without the route the bridge
reaches nothing". It lists nine things the route's record must decide. This is that record. It adds two
things a reader of SD-046 asked for: a call timeout sized for the calls that carry files (neither
`McpHttp` nor `McpServer` has one today), and a plain statement that unattended use is not covered (above).

## 2. Facts from the code on main

Each fact names the file and the function that shows it. Nothing here was run on a workspace.

| # | Fact | Where |
| --- | --- | --- |
| F1 | `McpHttp` is an ASGI app: stateless, JSON-only streamable HTTP. It refuses a request with no person (`401`, `-32600`), and otherwise hands the request to the SDK's `StreamableHTTPSessionManager` with `TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins)` and `max_request_body_size=max_body_bytes`. Defaults: `origins=()`, `max_body_bytes=1_048_576`. It has no timeout of any kind | `packages/batten-mcp/src/batten/mcp/_http.py`, `McpHttp.__init__`, `__call__` |
| F2 | `McpServer.call` builds an `OperationCall(operation, arguments, actor, key)` and awaits `invoke(call)` inside `surfaced("mcp", client)`. An exception from `invoke` becomes `uncertain` (change) or `unavailable` (read). `person_id` is never set here. Default `max_result_bytes=1_048_576`; a larger result is the tool error `result_too_large`. A success returns the JSON text **and** the same value as `structuredContent`, so a result of N bytes is about 2N on the wire | `_server.py`, `McpServer.call`, `_outcome` |
| F3 | `McpServer.tools` lists the tools for which `permitted(actor, operation)` is true, and a `permitted` that raises hides the tool. A call to a hidden tool still goes to the host | `_server.py`, `McpServer.tools` |
| F4 | The gate resolves the person: `identities.identify(request)` reads the Apps headers (`x-forwarded-email`, `x-forwarded-user`; none, two or malformed ones are refused), then `host_of(request)` must equal `[hostname]` (for Apps, `x-forwarded-host`), then any method but `GET` and `HEAD` needs exactly one `Origin` equal to the App's origin, then admission (`identities.refusal`, with `WorkspaceMe` in `token` mode). It sets `request.state.actor`, strips `x-forwarded-access-token` and nothing else (`strip=apps_private_header`), and answers every refusal `403 {"status": "denied", "code": "denied"}` plus a reason-only ingress record | `hosting/databricks/_gate.py`, `RequestGate.refusal`, `_http`; `_apps_headers.py`, `AppsHeaders.identify`, `apps_private_header`; `_platforms.py`, `APPS_PLATFORM` |
| F5 | The App's origin is `BATTEN_APP_ORIGIN`, and `hostname_of` accepts only `https://<host>` with no port, path or userinfo. The gate and `EmbeddedHost` hold the same two values (`self._origin`, `self._hostname`) | `_environment.py`, `origin_from_environment`; `_serving.py`, `hostname_of`; `embedded.py`, `EmbeddedHost._setup` |
| F6 | An embedded application builds its own Starlette app and mounts `batten.api` at `/api`; `EmbeddedHost.gate(app)` wraps the whole app in `_Front` and the gate; `_Front` answers `/readyz`, the liveness path and the sign-in paths itself, before the gate. `EmbeddedHost.open()` starts the host's lifespan and builds the `/api` router. No code mounts `McpHttp` | `embedded.py`, `_Front`, `EmbeddedHost.gate`, `open`, `_routes`; `examples/embedded-host/app.py` |
| F7 | Operations on the host come through `call_in_scope(host, call, scoped)`, which calls `host.invoke_scoped` or `host.invoke`. `Host._invoke` then sets `person_id = permanent_person(identity, actor)` on the call, so every surface gets the permanent id from the host, not from the caller, and checks `identity.check(actor, operation)` before it runs. `DatabricksIdentities.check` also requires the person to still be admitted and, with groups, still resolvable | `_routes.py`, `call_in_scope`, `operation_reply`; `packages/batten/src/batten/runtime/__init__.py`, `_invoke`; `runtime/_standing.py`, `permanent_person`; `identity.py`, `check` |
| F8 | The operation route reads at most **16,384 bytes** of body (`read_call`). Files do not travel on it; the host has a separate `/transfers` route for them | `_envelope.py`, `read_call`; `_serving.py`, `transfer_routes` |
| F9 | The host caps every call's inputs, on every surface: `OperationCall.snapshot()` runs `snapshot_transport`, which allows 16,384 values and **8,388,608 bytes** of text and of encoded JSON. A call over it is refused `invalid` with code `invalid_inputs`, and the refusal is audited. The generated UMF readers and results use the same 8 MiB figure | `packages/batten/src/batten/contracts/_values.py`, `snapshot_transport`; `runtime/__init__.py`, `_invoke`; `umf_postgres/generated.py`, `max_input_bytes` |
| F10 | The host has a call deadline: `Limits.timeout_seconds = 30.0` becomes `HostConfig.timeout_seconds`. An operation's `timeout_seconds` can only lower it, because `call_limit` is `min(operation.timeout_seconds, config.max_operation_seconds or limit)` and the Databricks host builds its `HostConfig` **without** `max_operation_seconds`. On expiry `_dispatch` returns `unavailable` (read) or `uncertain` (change) with code `timeout` | `_serving.py`, `Limits`, `Serving`; `runtime/_limits.py`, `call_limit`; `runtime/__init__.py`, `_dispatch` |
| F11 | `McpServer._outcome` drops the code: a timeout reaches the client as the plain text `unavailable` or `uncertain` | `_server.py`, `_outcome` |
| F12 | `AppsProxy` (slice 1a) wraps any ASGI app. For a bearer token the fake issued it sets `x-forwarded-email`, `-user`, `-host` (copied from the request's own `Host`) and `-access-token`, removes `Authorization`, and overwrites caller-sent forwarded headers. An unknown token gets `401`, a `302` or a `307`; `refusing = True` refuses everything. It has no model of the real proxy's `Host`, of passing `Authorization` on, of a body cap or of a timeout | `packages/batten-testing/src/batten/testing/_proxy.py`, `AppsProxy` |
| F13 | A catalog is not in the release. The release's pins are the document, bundle, worker, renderer pages and install plan; no code reads a `batten.mcp` document on the Databricks host | `_release.py`, `read_release`; CONTRACT-039 "Not built" |
| F14 | A call's audit frame carries the actor, the operation id, the status and code, `via`, `client` and the `traceparent`. A call refused inside `McpServer` before the host (unknown tool, `invalid_arguments`, `invalid_key`) writes no frame. A refusal inside the SDK (`Host`, `Origin`, size) happens before any batten code runs and writes nothing | CONTRACT-039 "Audit" and conformance 6; `_server.py`, `McpServer.call`; `_http.py` |

## 3. The design

### 3.1 The route, and who mounts it

**The host answers `/mcp` itself.** An application writes no MCP code and mounts nothing. When the
deployment pins an MCP catalog (3.7), `EmbeddedHost.gate(app)` wraps the application in one more ASGI
layer, **inside** the gate and outside the application:

```text
Apps proxy -> _Front -> RequestGate -> _McpMount -> McpHttp           (path == /mcp)
                                                  -> the application (every other path)
```

- `_McpMount` sends `scope["path"] == "/mcp"` to `McpHttp` and everything else on to the application, as
  `_Front` already does for `/readyz`. `/mcp` is then a path the host reserves, like `/readyz` and the
  liveness path (`EmbeddedHost._setup` refuses a liveness path of `/readyz` the same way). An application
  that already serves `/mcp` and pins a catalog is a conflict: the host refuses to start, and says so.
- A deployment with no pinned catalog has no `/mcp`: the path goes to the application, which may answer it
  as it likes. Nothing changes for an application that does not serve MCP.
- `EmbeddedHost.open()` enters `McpHttp.running()` beside the host's own lifespan, because the SDK's
  session manager needs its task group, and leaves it when the host drains.
- `GET /mcp` is answered `405` by the SDK (CONTRACT-039). It passes the gate, which checks no `Origin` on a
  `GET`, and so reveals nothing a signed-in person could not already learn.

Because the layer sits behind the gate, a request reaches `McpHttp` only after the host check, the
`Origin` check and admission, and `request.state.actor` is set. There is one verifier and one token path:
the gate's, unchanged (SD-046 3.2). `McpHttp`'s `person` is `request.state.actor`. Nothing in the route
reads a bearer token, calls `WorkspaceMe` or decodes a header.

### 3.2 Who the person is

The person is whoever the gate resolved for the request, from the Apps proxy's headers, with `WorkspaceMe`
and the forwarded token in `token` mode (F4). A request from the bridge and a request from the browser
resolve to the same `Actor`, because the proxy turns both sign-ins into the same forwarded headers. The
route adds no identity of its own.

- **The idempotency key** is `uuid5(.. application, "mcp", actor.subject, client key)` (F2). On Apps,
  `actor.subject` is the proxy's `x-forwarded-user` (F4), stable for a workspace user. The key does not
  use the permanent id, and need not: it only scopes one person's retries.
- **`Authorization` is dropped before the application sees the request.** On the Apps platform the gate
  strips `x-forwarded-access-token` only (F4). The bridge sends the person's full workspace token as
  `Authorization` (SD-046 3.1), and whether the Apps proxy passes it on is unknown. So the Apps platform's
  `strip` also drops `authorization` (a one-line change to `apps_private_header`, with the name changed
  to say what it now does). It is dropped on **every** path, not only `/mcp`: no application route has any
  use for a bearer token that is the person's own, and a rule that differed by path would be a second
  place to get wrong. The owner accepted this (decision 2).
  **The cost, stated plainly:** application code that reads `Authorization` on an Apps request, for its own
  purpose, stops seeing it. Batten has no such code, and no record says an application may rely on the
  header, but the application's own routes are the application's, and this one is a change they feel. The
  slice that makes it says so in the release notes and the guide.
- **Forwarded headers sent by a client** are trusted exactly as the gate trusts them today. Whether the
  Apps proxy overwrites them is unproven (SD-046 section 4) and this record does not make it better or
  worse. See section 7.

### 3.3 Entitlements per tool

**The same grant path as an operation, and no other.**

- **A call** is an `OperationCall` made by `McpServer.call`, and the route's `invoke` is
  `call_in_scope(host, call, composed)`, the function the operation route uses (F7). The host sets
  `person_id`, checks `identity.check(actor, operation)`, applies resource entitlements (CONTRACT-035) on
  the inputs, runs the call and writes the frame. A grant that names the person's permanent id (SD-042)
  therefore decides an MCP call as it decides a browser call, and an application reads `call.person_id` the
  same way on both. The tool's schema can only narrow the operation's own inputs, and a tool never takes a
  person argument (CONTRACT-039).
- **A listing** uses `permitted(actor, operation) = host.services.identity.check`, the same method the host
  calls on a call. It is a courtesy: a hidden tool still reaches the host on a call and is refused there
  (F3). A person removed from the roster mid-session is refused on the next request, because the gate runs
  admission on every request and no state is kept.
- **A person-only operation** is never in a catalog (CONTRACT-039 admission), so it cannot be called here.
- **No tool-level grant exists.** There is no new permission, role or list for MCP. An operator who wants a
  person to lose a tool changes their grant on the operation, as for any surface.

### 3.4 The Origin rule: one value, given twice

The gate's `origin` is `BATTEN_APP_ORIGIN` (F5). The route gives **that same string**, from the same
`EmbeddedHost._origin`, to `McpHttp` as `origins=[origin]`. It is not read twice from the environment and
not configurable apart from it. Both checks then accept exactly the bridge's request (it sends the App's
origin) and refuse any other `Origin`, so a page in a browser on another origin gets `403` from the gate,
and a request with no `Origin` gets `403` from the gate on `POST`. The SDK's own check is a second line
for the same header. (A client that sends no `Origin` never reaches `McpHttp`: the gate refuses it first.)

`hosts` is the one value that is not decided from the code. The gate checks `x-forwarded-host`, which the
Apps proxy sets. The SDK checks the `Host` header, which behind a proxy may be an internal address. Only a
workspace shows it. So the route fails closed and says how to fix it: `hosts` is the App's hostname by
default, and the deployment's pinned catalog document may name more `Host` values (3.7). With a wrong
value every call gets `421` and nothing else breaks. The gate has already checked the App's own host
through `x-forwarded-host`, so a `Host` entry is a second line, not the first.

### 3.5 Request limits: 12 MiB against 8 MiB

**The host's 8 MiB wins, and the wire bound does not decide it.**

- A file-carrying tool call has a JSON-RPC body, and inside it the tool's `arguments`. The host refuses
  inputs over 8 MiB of text on every surface, as `invalid: invalid_inputs`, audited (F9). That limit is in
  `OperationCall.snapshot()`, which every call passes, so no route can raise it, and raising it would move
  the figure for generated table code and for every surface at once.
- A body of 12 MiB can only hold at most 8 MiB of arguments text, plus the envelope and any JSON escaping
  of the text. So 12 MiB is a sound **wire** bound for an application with file tools: it lets the legitimate
  8 MiB case in, with room for the envelope, and no more. It is a cap on memory held before the call, not
  the limit on a call.
- What that means for a file: a file sent as base64 text is at most about 6 MiB (8 MiB of text is about
  6 MiB of bytes). A tool call that carries more is refused by the host with the audited code
  `invalid_inputs`, and the client sees `invalid: invalid_inputs`. A file of up to 12 MiB cannot be sent
  inline by this route. SD-046's test 7 (12 MiB passing through the relay) is a property of the relay, and
  stays true; what the App accepts is this section. The owner accepted this (decision 1): a later upload
  route, which this record does not design, can carry bigger files.
- **Results.** The result bound is `max_result_bytes`, applied to the JSON text. The response carries the
  value twice (F2), so a bound of N bytes can put 2N on the wire. The host's 8 MiB also caps what its generated table
  readers return (F9), so a `max_result_bytes` above 8 MiB is moot for a tool that reads tables. It matters
  only for an operation of the application's own code. The route allows up to 12 MiB of text for that case
  and says plainly that the response is then about 24 MiB. A result over the
  bound is the tool error `result_too_large`. **If a change succeeded and its result was too large, the
  host's frame says `succeeded` while the client sees an error.** The record warns every application:
  tools that change data return small results.
- **How a deployment sets them.** Two settings, in the pinned catalog document (3.7), `max_body_bytes`
  and `max_result_bytes`. Defaults are today's 1 MiB each. The host refuses a document that sets either
  above 12 MiB, and a body setting below the result setting is allowed. Nothing a request carries changes
  them.

### 3.6 The call timeout

**Facts.** The host has a deadline of 30 seconds (F10). It is enforced in the runtime: the call's task is
cancelled and the outcome is `unavailable` or `uncertain`, code `timeout`. It cannot be raised per
operation on the Databricks host today, because `max_operation_seconds` is not set. The MCP path adds
nothing before or after it: a slow body read, a hung `invoke` or a slow response write is bounded by
nothing in `McpHttp` or `McpServer`.

**Design.** Three bounds, innermost first.

1. **The host's operation deadline, now raisable.** The Databricks host's `Limits` gains
   `max_operation_seconds`, set from the same pinned document (3.7; default none, so today's 30 seconds
   holds). An operation that declares `timeout_seconds` may then run up to that ceiling. A tool that
   carries a 6 MiB file declares what it needs, say 90 seconds, and the deployment sets the ceiling to 90
   or more. The cost: the ceiling also bounds every other operation that declares a longer time, and
   `_capture` and drain waits still use the base 30 seconds. The owner accepted this (decision 3). A longer ceiling also
   interacts with `max_concurrency` (4): each long call holds one of the four slots for as long as it runs,
   so four 90-second file calls stop every other call until one ends.
2. **A backstop in `McpServer`.** `McpServer(..., call_timeout_seconds=...)` wraps `invoke(call)` in
   `asyncio.timeout`. It exists for a host that hangs, not as the usual limit. It is **one value for the whole
   server, not one per operation**: the route sets it to the host's ceiling (`max_operation_seconds`, or the
   base 30 seconds when none is set) **plus 10 seconds**. A shorter operation is therefore still bounded
   first by the host's own deadline for that operation, and the backstop only covers a hung host. It is set
   so that the host's own deadline always fires first and carries the code. When the backstop fires, the existing `except Exception` makes it `uncertain` for
   a change and `unavailable` for a read (F2). The value is required when the server is built for HTTP, and
   absent for stdio, where the person's own client waits.
3. **A body-read bound in `McpHttp`.** `McpHttp(..., body_timeout_seconds=...)` wraps `receive`: if the
   whole body has not arrived by then, the request is answered `408` with a JSON-RPC error. Default 60
   seconds, which at 12 MiB asks only for about 0.2 MiB per second. It covers the time before any call
   exists, so nothing was changed when it fires.

**What the caller sees.**

| Case | Status | The client gets |
| --- | --- | --- |
| The host's deadline, a read | `200` | tool error, text `unavailable` |
| The host's deadline, a change | `200` | tool error, text `uncertain` (the change may have happened; retry with the same client key) |
| The backstop | `200` | the same two texts |
| The body not received in time | `408` | JSON-RPC error `-32600`, `request timed out` |
| The Apps proxy's own limit, if shorter | whatever the proxy sends | the bridge turns it into a JSON-RPC error with the status (SD-046 3.1) |

The code `timeout` stays in the host's frame (F10) and is not added to the tool result (F11). That keeps
CONTRACT-039's result table as it is, and an application that wants a client to know can say so in its
own error text. **What only a workspace shows:** the Apps proxy's own request time limit and body size
limit. If the proxy cuts a call shorter than the host's deadline, the client sees the proxy's answer and
the host may still finish the change. This is why a change carries a client key and why `uncertain` says
retry.

### 3.7 What the deployment declares

The catalog is a document of the **deployment**, pinned like `worker.mjs` (F13), not of the release:

- `prepare_databricks_app.py --profile databricks-apps-mcp --mcp-catalog FILE` reads the file, and the
  host descriptor's pins carry its digest. The document is the `batten.mcp/1` settings of CONTRACT-039,
  plus an optional `http` object: `max_body_bytes`, `max_result_bytes`, `max_operation_seconds` and
  `hosts`. The environment digest pins the descriptor, so nothing the App runs can change the catalog,
  the limits or the allowed hosts (ADR-027 decision 3's rule, applied to one more document).
- `load` refuses a descriptor that pins a catalog under the `databricks-apps` cohort, whose environment
  has no MCP SDK. It says which profile to prepare. `admit` then checks the catalog against the
  release's operations with `check_catalog`, so a bad entry refuses at start, not at the first call.
- A deployment with no catalog serves no `/mcp`.

### 3.8 Stateless POST only

**Stateless, JSON only, `POST` only.** No `GET`, no event stream, no session id, as CONTRACT-039 decision
2 and SD-046 3.1 have it. The reason is the same: the revision needs no session and a call is one host
call with its own deadline. A long call is one held request. It is not a stream, so there are no progress
messages, and the person's client sees nothing until the call ends. Streaming would need a second
transport, proxy behaviour that no one has shown, and an audit story for a call that outlives its
request. Not designed here.

### 3.9 Errors

| Condition | Where | The client sees |
| --- | --- | --- |
| No or ambiguous forwarded identity, host not the App's, `Origin` missing or foreign, person not admitted | gate | `403 {"status": "denied", "code": "denied"}`; a reason-only ingress record. The gate does not answer in JSON-RPC (SD-046 section 6, item 6): the bridge maps the status, and a direct HTTP client sees the gate's body |
| `Host` header not in `hosts` | SDK | `421` |
| `Origin` not the App's | SDK (second line) | `403` |
| `GET`, other methods | SDK | `405` |
| Body over `max_body_bytes` | SDK | `413` |
| Body not received in time | `McpHttp` | `408`, JSON-RPC `-32600` |
| Wrong content type, revision or headers | SDK | `400` or `415`; `-32022` for a revision other than 2026-07-28 |
| Unknown tool | `McpServer` | JSON-RPC `-32602` |
| Arguments not valid for the tool, bad key | `McpServer` | tool error `invalid_arguments`, `invalid_key`; no host call |
| Inputs over the host's 8 MiB | host | tool error `invalid: invalid_inputs` |
| Refused by the host (grant, entitlement, state) | host | tool error `<status>: <code>` |
| Deadline or backstop | host or `McpServer` | tool error `unavailable` or `uncertain` (3.6) |
| Result over `max_result_bytes` | `McpServer` | tool error `result_too_large` |
| The host is draining or not open | `_Front` | `503 {"status": "unavailable"}`, before the gate |

### 3.10 The audit record of a call

Who, what and result, as the host already records them (F14, CONTRACT-039 "Audit"): a call that reaches
the host writes the frame the same call from the browser writes, with the actor (so the person), the
operation id, the status and code, `via: mcp`, the client's own name and the `traceparent`. The same
frame is in the PostgreSQL audit and in the OTLP copy. **What is not recorded today, and this record
adds:** a request refused by the SDK (`421`, `403`, `413`, `405`) or by the new `408` leaves nothing. The
route gives `McpHttp` a callback, `refused(reason)`, and the host passes `RequestGate.note`, so each such
refusal becomes a reason-only ingress record (`mcp_host`, `mcp_origin`, `mcp_size`, `mcp_method`,
`mcp_timeout`) next to the gate's own. They carry no person, because the SDK has refused before anyone
was resolved to the route. A call refused inside `McpServer` before the host (unknown tool, invalid
arguments) still writes no frame, as CONTRACT-039 conformance 6 says; this record does not change that.

## 4. The stand-in: what `AppsProxy` must cover

The one stand-in stays `AppsProxy` in `batten.testing` (F12). It is by construction a fake of the real
proxy, so every case below shows what Batten does given the proxy behaves as the stand-in does. None
shows what the real proxy does. It needs these options, each a parameter of the existing class:

| Option | Why |
| --- | --- |
| `host_as`: the `Host` the App receives (default the request's own; a test sets an internal address) | to show that `hosts` fails closed with `421` when the `Host` is not the App's name, and passes when the descriptor names it (3.4) |
| `pass_authorization`: keep `Authorization` on the forwarded request (default removed) | to show that the Apps platform's `strip` removes it before the application and the SDK see it (3.2) |
| `person_headers_only`: forward the email and user headers without a bearer (the browser's sign-in) | to show that the browser and the bridge resolve to the same actor |
| `max_body_bytes`, `delay_seconds` (hold a request before answering) and `cut_after`: answer `413` or `504` itself | to show what the caller sees when the proxy's own limits are shorter than the host's (3.6) |
| `unsigned="307"` to the App's own path (exists) | the bridge's no-redirect rule (SD-046 test 4) |

Cases, each against an `EmbeddedHost` with a fabricated catalog on pgserver, except the first three,
which need only `McpHttp` in process:

1. `Origin`: the App's origin passes both checks; another origin and no origin are `403`; one value is
   given to both (an assertion on the wiring, not two reads of the environment).
2. A body just over `max_body_bytes` is `413`; a body not received in `body_timeout_seconds` is `408`.
3. The backstop turns a hung `invoke` into `uncertain` and `unavailable` by operation kind.
4. A call as person A and as person B (two tokens) is two actors: each frame names its person, `call.person_id`
   is the permanent id, and a grant that names A's permanent id lets A call a tool and refuses B, the same
   result the operation route gives.
5. A tool hidden from a person is absent from `tools/list` and refused with a frame when called.
6. A person removed from the roster between two requests is listed no tools and refused the call.
7. 8 MiB of arguments is accepted, 8 MiB plus one is `invalid_inputs` with an audited frame; a 12 MiB
   body is accepted by the wire bound and refused by the host.
8. An operation with `timeout_seconds` 5 and one with 90, with the ceiling set: the first times out at 5,
   the second runs to 90 on a fake clock.
9. `Authorization` is absent in the application and in the audit.
10. A request refused by the SDK writes an ingress record with a reason and no person.
11. A deployment with no catalog has no `/mcp`: the request reaches the application. A deployment with a
    catalog under `databricks-apps` is refused at load.

**What only a workspace can show.** These stay recorded as not shown, and nothing waits for a run:

- whether the Apps proxy overwrites a forwarded header sent by a client (the gate strips one header, not
  the others; the stand-in overwrites by construction);
- the `Host` value the App receives behind the proxy (3.4), and so the right `hosts`;
- whether the Apps proxy passes `Authorization` on, and whether it follows redirects for the SDK's
  client (SD-046 section 4);
- the proxy's own request time and body size limits (3.5, 3.6), which may be shorter than the host's;
- that a `POST` with a body of 8 MiB to an App passes the proxy at all;
- whether the proxy keeps a held request alive for 90 seconds.

## 5. Alternatives rejected

| Alternative | Why not |
| --- | --- |
| Each application mounts `McpHttp` from its own code (what is possible today) | Every application would choose its own `hosts`, `origins`, limits and timeout, and could mount it outside the gate. CONTRACT-039's open question 1 already recommends the host serve it |
| A route with its own sign-in check or token read | A second verifier and a second token path. SD-046 3.2 rules both out |
| Raising the host's 8 MiB cap for MCP | The cap is in `OperationCall.snapshot()` for every surface and in generated table code. One surface cannot raise it, and raising it everywhere is a decision about the runtime's memory, not about a route |
| A call timeout only in `McpHttp` (around the whole request) | Cancelling a request mid-change would hide the host's own `timeout` code and leave the outcome to the SDK's task handling. The host's deadline stays the real one; the backstop is only a net |
| Streaming responses for long calls | 3.8 |
| `Authorization` dropped only on `/mcp` | A rule by path is a second rule to keep right (3.2) |

## 6. Records that the route changes

This record edits none of them. Each is the owner's decision. Where a sentence is quoted, it is the
current one.

**[CONTRACT-039](../contracts/CONTRACT-039-mcp-server.md)**

1. Status line: "no host mounts the HTTP transport yet ([Not built](#not-built))." Proposed: "the Databricks
   host mounts the HTTP transport at `/mcp` for a deployment that pins a catalog (SD-049)."
2. Streamable HTTP transport, first sentence: "`McpHttp(server, person, invoke, hosts=..., origins=...)`
   is an ASGI app the application mounts (for example at `/mcp`), after the host's gate". Proposed: add "On
   the Databricks host the host mounts it at `/mcp` itself, and its signature gains `body_timeout_seconds`
   and a `refused` callback; `McpServer` gains `call_timeout_seconds`."
3. The same table, the row "body over `max_body_bytes` (default 1 MiB) | 413". Proposed: add the row "body
   not received within `body_timeout_seconds` | 408".
4. Bullet "`hosts` is required: ... Served on a person's own machine it must listen on loopback". Proposed: add
   "On the Databricks host it is the App's hostname and the `Host` values the deployment's catalog document
   names."
5. Trust, HTTP: "`origins` lists the browser origins allowed to call; a request with any other `Origin` is
   refused". Proposed: add "On the Databricks host it holds the App's own origin, the value the gate checks."
6. Trust, HTTP: "A client that sends no `Origin` (not a browser) is not refused for that by `McpHttp`."
   Proposed: add "On the Databricks host the gate refuses it first."
7. Results, "`unavailable`, including a timeout": no change, but add "The host's deadline fires first;
   `call_timeout_seconds` is a backstop."
8. Not built, the paragraph "The Databricks host mounts no `McpHttp`: an application can wire it from its
   own code today ... The `/mcp` route of the Databricks host is the next slice." Proposed: replace with a
   statement of what is built when the slices land, and keep the second bullet.
9. Open Question 1 (host or application serves MCP): answered "the host, from the deployment's pinned
   catalog" and moved to Decisions as decision 5.
10. Conformance: add the cases of section 4 as items 11 to 15.

**[ADR-027](../adr/ADR-027-an-app-that-serves-mcp-runs-in-its-own-locked-profile.md)**

11. Decision 6: "The `/mcp` route in the Databricks host and the local bridge that relays stdio to it are
    not built; this record admits the packages an App needs to serve them." Proposed: "The `/mcp` route
    is SD-049's and the local bridge is SD-046's; this record admits the packages an App needs to serve them."
12. Decision 3: add "A descriptor that pins an MCP catalog under the `databricks-apps` cohort is refused at
    load."

**[ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md)**

13. Consequences, last bullet: "gRPC export, presence, Lintel and the MCP server are still in no host lock."
    It is already out of date by ADR-027. Proposed: "gRPC export, presence and Lintel are in no host lock;
    the MCP server is in the `databricks-apps-mcp` lock of ADR-027 and in no other."

**[ADR-025](../adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)**: no sentence changes. The route runs in
the App profile, and no operator command is added.

**CONTRACT-027** (permission requests) and CONTRACT-035 (entitlements): no sentence changes; the route
calls the host's existing checks.

Not an ADR or a CONTRACT, but made in the building slices: `ROADMAP.md` ("MCP served by the hosts"),
SD-046 section 6 (which this record answers) and its slice 1b, the jobs and guide pages that name `/mcp`.

## 7. Risks

- **A wrong `Host`.** Every call fails closed with `421` until the descriptor names the right value. It is
  visible and harmless, and only a workspace shows the value.
- **A forwarded header sent by a client.** If the proxy does not overwrite it, anyone who can reach the
  App and holds a valid sign-in could claim another's headers. That is the gate's existing exposure for
  every route, unchanged by `/mcp` and unproven either way. The route adds no path around the gate.
- **A call longer than the proxy allows.** The client sees the proxy's answer while the host may finish a
  change. Keys and `uncertain` are the answer; a limit shown by a workspace lowers the sizes of 3.5.
- **Memory.** Up to 12 MiB of body is held per concurrent call before the host's own cap applies, and up to
  about 24 MiB of response. The host's `max_concurrency` (4) bounds calls in flight, but the body is read
  before the host admits the call. A raised setting should come with a look at the App's memory.
- **Prompt injection through results.** CONTRACT-039's risk, unchanged.
- **Who is not covered.** Unattended use, any identity that is not a person admitted by the gate, and a
  host outside Databricks.

## 8. Slices

| Slice | Content | Size | Needs |
| --- | --- | --- | --- |
| S1 | `AppsProxy` options of section 4; its tests | Small: about 100 lines and 150 of tests, one day | Nothing |
| S2 | `batten.mcp`: `McpServer(call_timeout_seconds=)`, `McpHttp(body_timeout_seconds=, refused=)`, tests 2 and 3, `public-api.json` | Small: about 80 lines and 200 of tests, one day | Nothing |
| S3 | The host: `_McpMount`, the lifespan in `EmbeddedHost.open`, `permitted` and `invoke` from the host, the `Origin` and `hosts` wiring, `Authorization` in `strip`, the reserved path, ingress records for refusals; cases 1 and 4 to 10 on pgserver | Medium: about 250 lines and 500 of tests, two to three days | S1, S2 |
| S4 | The deployment: `--mcp-catalog` in `prepare_databricks_app.py`, the pin, `load` and `admit` checks, the `http` object, `Limits.max_operation_seconds`; case 11 and 8 | Medium: about 250 lines and 300 of tests, two days | S3 |
| S5 | Records and guide: the edits of section 6 that the owner approves, CONTRACT-039 "Not built", ROADMAP, the SD-046 slice 1b | Small: one day | S3, S4 |

S3 is R3 of SD-046 section 7. SD-046's slice 1b (tests 1, 2, 3 and 5 against the host) runs once S3 lands.

## 9. Questions for the owner

Each is one plain sentence, with a recommendation. None needs a workspace run or a credential.

All three were answered yes on 2026-12-29 (see the status line); they are kept as asked.

1. **Is it acceptable that one MCP call carries at most 8 MiB of text (about 6 MiB of file as base64), because the host's own input cap wins over the 12 MiB the authoring application asked for?** Recommendation: yes; the cap is the runtime's for every surface, and a file of up to 12 MiB needs its own record for an upload route.
2. **May the Apps platform drop the `Authorization` header from every request before the application sees it, not only from `/mcp`?** Recommendation: yes; a bearer token on an Apps request is the person's own, no application route needs it, and one rule on every path is easier to keep right.
3. **May the Databricks host take an optional `max_operation_seconds` from the deployment, so that an operation which declares a longer time than 30 seconds (the file tools, say 90) can have it?** Recommendation: yes, defaulting to none so that today's 30 seconds holds until a deployment asks.

## 10. What this record does not decide

A host outside Databricks (SD-047's later record); unattended MCP clients; streaming, prompts, resources and
earlier revisions (CONTRACT-039); an upload route for files over the cap; and the values the real proxy
gives (section 4, "only a workspace can show").
