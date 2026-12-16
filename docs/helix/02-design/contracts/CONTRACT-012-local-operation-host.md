---
ddx:
  id: CONTRACT-012
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-005
      kind: informed_by
    - id: CONTRACT-006
      kind: informed_by
    - id: ADR-016
      kind: informed_by
---

# CONTRACT-012: Local operation host and TypeScript client slice

**Contract ID**: CONTRACT-012
**Type**: library and local HTTP boundary
**Version**: 0.1.0

## Purpose

Implement a bounded local app slice of CONTRACT-001/005 without importing native
engines into generic runtime or treating local identity as production authentication.

## Scope and Boundaries

Generic contracts and runtime own host lifecycle, admitted operation metadata,
current authority, invocation limits and safe outcomes. The optional UMF tables
module owns native table binding. The optional ASGI module owns HTTP transport.
The approval app owns its original UMF business model, native configuration and
TypeScript interface. No direct database/client object crosses into the browser.

## Normative Surface

The local host uses frozen contract values and explicit service injection. Host
construction MUST be effect-free; start prepares the selected services, and close
revokes handles and closes only owned resources. Calls require running state,
an admitted operation and current host-bound identity. Native table binding and
validators preserve original model identity and outcomes rather than recompile SQL.

| Surface | Shape | Rules |
| --- | --- | --- |
| Local identity | Opaque server session cookie | HTTP-only, same-site strict, runtime-generated; no identity/role header authority |
| `GET /api/session` | Safe current actor or anonymous outcome | No native connection or credential |
| `POST /api/local-session` | `{actor: string}` | Loopback-only development mode, same-origin JSON, explicit fixed host allowlist |
| `POST /api/logout` | Empty JSON | Revokes the current session |
| `POST /api/operations/{operation}` | `{inputs: object, key?: string, phase?: string}` | Exact declared operation; phase invoke/observe; unknown fields refuse |
| Outcome | Safe status, result and original invocation identity | Distinguishes denied, invalid, precondition, success, pending/uncertain and capture loss |
| `PUT /api/transfers` | Object bytes; `x-batten-transfer` token; the token's media type | Creates one object of exactly the issued size |
| `POST /api/transfers` | Empty body; `x-batten-transfer` token | Returns one object as an attachment |
| Query | Declared read-only operation | No business mutation or command replay |
| Mutation | Stable original caller key | Input-preserving native receipt/observation; no automatic new-key retry |

The ASGI adapter MUST enforce configured host/origin, bounded request bytes,
concurrency and deadlines. Mutation endpoints require same-origin JSON, independent
of cookie policy. CORS cannot grant another origin access. Static assets contain
no credentials and use a restrictive content security policy. Startup MUST NOT
create roles, tables, migrate or grant access. Explicit maintenance is separate.

Local stub identities are available only on loopback under explicit development
configuration. They are not authentication for a remote, preview or production
host. Application inputs cannot choose the native principal or provider binding.

Safe durable audit and OpenTelemetry instrumentation are required host services.
Capture failure cannot silently report success. After a possible mutation it
retains uncertainty and the original key. Local captured spans do not establish
an OTLP receiver, production telemetry or native attribution beyond observed facts.

### File transfers

**Status:** built on the local host and on the standalone and embedded Databricks hosts, which share
one route. The Databricks hosts are tested on local PostgreSQL 18 and have not run on a workspace.
Resumable and ranged transfers are not built.

The host moves file bytes over HTTP without putting them in an operation's JSON.
[CONTRACT-006](CONTRACT-006-object-storage.md) object storage holds the bytes and owns their
limits and publication. This section adds only the transport and who may use it.

**An operation issues the token.** The application gives one `Transfers` value to its hook and to
the host. While the hook handles a signed-in person's admitted call, it calls `upload` (storage
resource, key, exact size, media type) or `download` (storage resource, key, media type,
filename), and returns the token in its result. The ordinary gate and audit for that operation
therefore decide who gets one. The browser never sends or sees the object key.

Rules:

1. A token is bound to the person, their session, the application, the issuing operation, the
   direction and the object. It is issued only inside a live scope of a declared operation. On
   Databricks the session is the forwarded user id, so a token follows the person across browsers. An upload token is also bound to the exact size and media type.
2. It is valid for 60 seconds by default (at most one hour) and for one attempt. Presenting it
   with a live session spends it, even if the attempt is refused or fails. A transfer that started
   in time may finish after the token expires.
3. At redemption the host resolves the session again, checks the issuing operation again and opens
   a scope. Storage then checks the application's declaration and the permission ledger for each
   read or write. A record rule that changed after the token was issued is not evaluated again; the
   short lifetime bounds that gap.
4. The token travels in a request header, never a URL, so it stays out of access logs, history and
   referrers. Both methods need the exact `Origin`.
5. An upload creates the object and never replaces one. `upload` writes the key the application
   chose with the create-only condition, and is refused where the store cannot enforce it.
   `upload_assigned` works on such a store. The host names the object with 128 random bits and
   returns that id, not a key. The object is in a namespace that only this route writes: every
   other storage call with a key or prefix there is refused, and listings leave it out. The write
   is create-only where the store enforces it. Elsewhere it has no condition, and the property
   rests on the namespace and on a token that writes once. One byte too many or too few stores
   nothing. The host does not inspect content, so the declared media type is the uploader's claim.
6. A download is always an attachment with `nosniff` and `no-store`, so stored markup cannot run
   as a page of the application.
7. The number of pending tokens is limited for each person and in total. The local host keeps
   tokens in memory, and a restart drops them. A Databricks host keeps them in the stores schema
   (component `transfers`), by their SHA-256. Any instance honours a token once; the limits and
   the expiry, in database time, hold across instances. Without that component a host that is
   given `transfers` does not start. If the store cannot answer, the attempt is `unavailable`.
8. A transfer runs under its issuing operation's time limit and holds one of the host's scopes.
9. Audit records `transfer:issue:<operation>` as `started` before a token exists, then as
   `succeeded` or `unavailable`; without the first frame there is no token. It records
   `transfer:<operation>` once for each attempt: `started`, or the status of a
   refusal before any byte moves (`denied`, `invalid` for a media type, `unavailable` when no scope
   is free) with its code. After `started`, the storage frames of the same request id say how it ended. No frame
   carries a token, key or filename. If the `transfer` frame cannot be written, nothing moves and
   the answer is `unavailable` with code `capture_unavailable`. A missing session or
   a changed actor is recorded as `identity:refused`, as for operations (CONTRACT-001).

| Transfer outcome | HTTP | Status |
| --- | --- | --- |
| Unknown, spent or expired token; wrong person, session or direction; access revoked | 403 | `denied` |
| Size or media type differs | 400 | `invalid` |
| No such object | 404 | `not_found` |
| The object already exists | 409 | `precondition_failed` |
| No scope or storage capacity; storage, the token store or audit failed; or a download timed out | 503 | `unavailable` |
| An upload timed out or its publication is unknown | 202 | `uncertain` |

After `uncertain` or a lost response, the application's own operation checks whether the object
exists. A failure after a download has started closes the connection short of `content-length`.

### Operation time limits

An operation may declare `timeout_seconds`. It replaces the host's default for that operation's
calls and for the scope opened for them. The operator's `max_operation_seconds` caps it; without
that setting the host's default is the cap, so an application alone can only ask for less. A scope
opened with an earlier deadline still wins. A mutation that times out stays `uncertain`. Agent turns
keep their own limits (CONTRACT-033). A job's run has its own ceiling, `max_job_seconds`
(CONTRACT-021), which only a batch actor's scope can use.

### Streamed outcomes (specified, not built)

A non-agent operation that reports progress will use the same `POST /api/operations/{operation}`
with `accept: application/x-ndjson`. Agent streaming stays Tether's (CONTRACT-033).

- Each line is one JSON object. `{"type": "progress", "data": {...}}` may repeat;
  `{"type": "outcome", "outcome": {...}}` comes exactly once, last, and holds the ordinary
  `OperationOutcome`.
- A call refused before it starts gets the ordinary JSON response and status. Once the stream has
  started the HTTP status is 200 and the outcome line carries the real one.
- Progress is never audited and never a result. The call's `started` and final audit frames are
  unchanged, and the outcome line is sent only after the final frame is written.
- A disconnect cancels the call: a query ends `cancelled` and a mutation `uncertain`, as today. A
  stream that ends without an outcome line is `uncertain` for a mutation, and the client observes
  the original key.
- The operation's time limit covers the whole stream. The host bounds line size and line count.

It needs an execution interface that can emit progress. It waits for a first application that
needs it.

## Precedence and Compatibility

CONTRACT-001 owns generic host semantics; CONTRACT-005 owns the UI boundary.
Native UMF source and SDK own persistence, row policy, receipts and codecs.
This local HTTP subset grants no whole-SDK or production compatibility claim.
Additional transports or authentication modes require their own qualification.

## Error Semantics

| Condition | Error / Outcome | Retry | Recovery |
| --- | --- | --- | --- |
| Unknown/revoked/foreign actor | Safe denial or nondisclosing absence | After legitimate policy change | No hidden record detail |
| Invalid input or undeclared operation | Invalid/refused | Correct the call | No provider effect |
| Stale revision or prohibited self-decision | Precondition/denial | Inspect current state | Preserve the newer record |
| Lost mutation acknowledgement | Uncertain original invocation | Observe original key | Never blindly issue a fresh decision |
| Capture/provider loss | Explicit unavailable/uncertain | Reconcile original outcome | No silent fallback |

## Examples

An app submits a request with a retained invocation key, then an independent
approver decides using the revision they inspected. If the requester edits first,
the stale decision cannot overwrite that edit. A lost decision response is
observed with unchanged original inputs and key.

## Schema Basis

Original app models use UMF core 0.10.0, `umf.tables` 0.1.0 and native table
operation 0.1. The inspected public source is the pinned UMF candidate in the
app build evidence. Local session/operation transport envelopes are host-owned
protocol metadata; they do not redefine business records or action semantics.

## Local application registry

The owner requires the local host's root `/` to be an application registry.
Each explicitly registered app has a unique stable slug, title, description and
packaged visual thumbnail. Entries link to `/apps/{slug}/`; the app's Batten brand
link returns to `/`. Registry content is host-owned metadata, never inferred by
scanning private application records or importing arbitrary discovered modules.
Only registered apps receive routes. Duplicate/invalid slugs refuse at composition.

App assets and APIs live under the same app prefix. Session cookies are scoped
to that app's API path; each app retains its own identity, authority, host services
and data binding. Listing an app grants no business access. Local origin/host
checks and security headers protect the registry as well as application routes.
Thumbnails are packaged fabricated previews, not live private-data screenshots.
The registry lists configured local apps; it makes no production discovery claim.
