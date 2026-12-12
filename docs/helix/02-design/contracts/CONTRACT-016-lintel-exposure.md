---
ddx:
  id: CONTRACT-016
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
---

# CONTRACT-016: Lintel GraphQL exposure

**Contract ID**: CONTRACT-016
**Type**: optional transport adapter
**Version**: 0.1.0. The `batten.lintel` module is distributed as `novirhyza-batten-lintel`. Install `novirhyza-batten-local[lintel]` for the PostgreSQL composition or `novirhyza-batten-lintel[d1]` for the prepared D1 composition. None of the `novirhyza-batten*` packages is published to PyPI yet, and PyPI carries `lintel-api` 0.1.0a1, 0.1.0a6 and 0.1.0a7 only. Both compositions pin `lintel-api==0.1.0a8`. `scripts/prepare_approval.py --lintel` always builds both wheels from the commits pinned in `.github/workflows/ci.yml` and installs those wheel files, so the package index cannot supply either package. Without `--lintel`, the approval install does not include GraphQL.
**Related**: CONTRACT-001/012; `packages/batten-local/README.md`

## Purpose

State what the shipped `batten.lintel` adapter promises, so an application can expose
operations the host already admits as a GraphQL API without gaining a second way to
reach data. This records current behavior; it adds none.

## Scope and Boundaries

The adapter exposes read and command operations through Lintel (GraphQL and Relay from
UMF). It is a transport. It does not authenticate, store data, define operations or
choose which are public. Both compositions pin `lintel-api==0.1.0a8`, the version CI tests the PostgreSQL and D1 paths against; a6 is no longer tested. Prepared D1 API 3 requires the a8 D1 profile validator.

## Normative Surface

Public names are in `scripts/public-api.json`: `ExposureConfig`, `ExposureOperation`,
`ExposureRecordRoot`, `ConnectionAdmission`, `LintelExecution`,
`prepare_connection_admission` in `batten.lintel`, and `HostScopeIngress` in
`batten.lintel.asgi`. Host composition adds `GraphqlExposure` and
`GraphqlOperation` on `batten.hosting.local` and `batten.hosting.local.graphql`.

1. **Same gates.** `LintelExecution(host, config, native, ...)` wraps an existing
   `batten.runtime.Host`. Every request goes through the host's admission, permission
   and audit. The adapter never calls a table provider directly.
2. **Declared exposure only.** `ExposureConfig` pins the application artifact, the API
   and source digests, the exposed operations and the capability pins. An operation not
   listed is not reachable.
3. **Refusal at construction.** Record roots need a verified generated executor, and API
   connections need explicit record roots. Otherwise construction raises `ValueError`.
4. **Host-owned scope.** `HostScopeIngress(host, api_digest=..., resolve_actor=...,
   max_response_bytes=...)` gives a separately mounted Lintel router a request scope the
   host owns. It refuses an empty API digest or a response bound below one byte. The
   actor comes from `resolve_actor`, never from the request body. A finished response
   over `max_response_bytes` is HTTP 400 `RESPONSE_TOO_LARGE`: it names no rows and no
   row count, and the caller asks for fewer rows or fields. A host whose changes can
   return large answers must bound them before they run. When GraphQL is enabled, a
   configured response limit below 4096 bytes is refused at startup.
5. **Import isolation.** Generic core and ASGI code import neither Lintel nor GraphQL.
   Host composition imports the adapter only inside the GraphQL route, and only
   when `LocalApplication.graphql` is set and the extra imports. A missing extra
   leaves the host without that route.
6. **The schema is the version.** `GraphqlExposure.schema` is the bytes of the schema
   file; their SHA-256 is the API digest. Any changed byte gives a client of the old
   file HTTP 412 `API_MISMATCH` before anything runs. The promise covers the schema,
   not limits or row rules. The host refuses to start if the schema built from the
   file differs from what its resolvers serve in anything but order and descriptions.
   The route, and so the check, exists only with the extra.

For a D1 Record root, `D1ExposureRecordRoot` pins the source, artifact, binding,
Record key and Field wrappers. The host's application digest is the source
digest. `d1_selected_capabilities` derives the exact selected-execution pins
from the prepared API and D1 artifact. `LintelExecution` verifies those pins
against the host before serving queries. Lintel sends Relay connection
selections through Batten's prepared request scope.

## Compatibility

The adapter follows the major version of `batten.data.relational/1`: it requires a host
whose table provider supports that major. A change of the pinned Lintel major is a
breaking change here.

## Approval desk

`examples/approval-desk` sets `LocalApplication.graphql`. When the extra imports,
the local host mounts `/apps/approval-desk/api/graphql` for the five host operations
the desk already admits: `list`, `get`, `submit`, `edit` and `decide` (native
`list_requests`, `get_request`, `submit_request`, `edit_request`,
`decide_request`). Resolvers call `LintelExecution.session`, which calls
`host.invoke`. They do not call a table provider. The session cookie stays on
`/apps/approval-desk/api`, which now covers the GraphQL address, so a standard
cookie jar carries `batten_local` and the client still sends `x-lintel-api`.
A client may also send `x-batten-actor`, the subject it believes is signed in. Any other
value, an empty one, or the header sent twice is HTTP 409 `ACTOR_CHANGED`: nothing ran
and the invocation key is unused. The header never grants anything.
The schema is the desk's own `schema.graphql`. It is not Lintel's
`create_router` output and it is not a `lintel.prepared-api/5` document. The
native table passed to `LintelExecution` is an admitted inventory pin (`SELECT 1`
programs for the two reads); the route does not execute that SQL. Its digests,
including the exposure `source_digest`, are SHA-256 hashes of the values this
inventory declares. They are not a UMF source tree, a Weft build, or a receipt.
The exposure lists no record roots, so the route opens a host selected session
with the ingress pin `request-snapshot-1` around each query. That pin is not a
database snapshot. The desk does not freeze a page. `get` calls `get_request`.
`list` calls `list_requests` for at most 13 rows, below the table maximum of
50, so a page of 240-character titles at four UTF-8 bytes each, plus one
continuation cursor, fits in the shipped 16384-byte response. One row,
every field, one alias, and one continuation always fits, including a stored
title of control characters. A control character in a title is INVALID when
the request is opened. Edges have no
cursor. `pageInfo.endCursor` is the table continuation after the last row's
primary key, sent once. The next page sends that cursor with the same page
size. A different size is INVALID. If that row is gone, the next page still
starts after that key. An empty cursor, a cursor with a non-ASCII digit, or
any other unusable cursor is INVALID. A read is whole or
refused: after any refusal or failure `data` is null and the first refusal is the
only error. A refusal means the same as on the HTTP API
([names](../solution-designs/SD-009-browser-graphql-client.md#4-what-an-answer-may-contain)).
If the session ends before a read's answer is sent, the answer is 401 `DENIED`
with no data. A change that may be saved skips that last check, so it is still reported.
A change with no definite outcome, such as a timeout, normally answers HTTP 200
with `{"status": "unknown", "invocationKey": <the key sent>, "durability":
"unknown"}`, but it can also end in an error or a lost answer. After any error, lost
answer, or unknown result for a change, look it up before sending it again: post the
original inputs and invocation key with `"phase": "observe"` to
`/api/operations/{operation}`. If you retry, reuse the same inputs and key. The
lookup never runs the change: 200 `succeeded` means saved, 202 `uncertain` means not
confirmed yet.
This is not a database transaction. Mutations do not share those reads. A
later request sees later commits. `HostConfig.selected_capabilities` carries
the pin only when an exposure is set. The GraphQL body stops at the host
`max_body_bytes` (a larger body is HTTP 400 `INVALID`). A different
`x-lintel-api` is HTTP 412 `API_MISMATCH`, before the body is read. A query with
more than 500 tokens, 8 arguments on a field, 16 arguments in all, 16
variables, depth 7, 8 aliases, or 32 steps is HTTP 400 `LIMIT`; each field,
fragment use and inline fragment is one step. Introspection is off: `__schema`
and `__type` are HTTP 400 `INVALID`, and `__typename` is served.
HTTP operation calls have no scope. They still accept only plain strings and
still return `{recovered, durability}`. A `{string: ...}` input is invalid on
that route. It is accepted only on a GraphQL scope (an API digest and
`request-snapshot-1`). A hook opens a scope without those pins, so HTTP on a
host that has hooks still rejects the wrapped form. An unexpected resolver
exception is logged on the server and returned as `BUSY`. A query or variables
the schema does not accept are one `INVALID` error without the library's text.

## Open Questions

1. Resolved for this mount: `/apps/approval-desk/api/graphql` exposes `list`, `get`,
   `submit`, `edit` and `decide`. The desk's read-only page uses its two reads
   through generated queries (SD-009). A prepared API 5 document, Relay global IDs
   and a client for changes are not part of it.
2. Whether exposure becomes a capability applications can require, with an interface ID.
