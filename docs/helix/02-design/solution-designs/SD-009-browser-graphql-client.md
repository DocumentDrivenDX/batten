---
ddx:
  id: SD-009
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: FEAT-002
      kind: derived_from
    - id: CONTRACT-016
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: ADR-015
      kind: informed_by
---

# SD-009: GraphQL from the browser, through a generated TypeScript client

**Status**: Design for approval. Nothing in it is built. It covers the first browser slice
of UI-13 (FEAT-002) on the local host. Section 5 lists the owner's decisions.

## 1. Today

The approval desk serves five operations at `/apps/approval-desk/graphql` when the `lintel`
extra is installed (CONTRACT-016). Login sets `batten_local` with path
`/apps/approval-desk/api`, so a browser never sends it to that route and the page gets 401.
The schema is a string in `batten-local` (`_graphql_route.py`), and `x-lintel-api` is the hash
of a label, so a schema change does not change it.

## 2. How the browser is recognised

**Choice: mount the same GraphQL app at `/apps/<slug>/api/graphql`, and stop serving
`/apps/<slug>/graphql`.** The existing cookie then reaches it. It is one in-process mount, as
realtime already does at `/api/realtime/{channel}`, not an HTTP proxy. Login, logout, the
cookie and `_routes.py` do not change.

Widening the cookie to `/apps/<slug>` is rejected. It would send the session with every page
and asset request, leave cookies at the old path behind, and make a second authenticated prefix.

| Concern | Rule |
| --- | --- |
| Forged requests | The existing guard (`guarded` in `batten.asgi`) wraps every route: loopback client, exact `Host`, and for anything but GET an exact `Origin`; a missing `Origin` is refused. GraphQL accepts POST only (GET is 405), `application/json` only (415) and requires `x-lintel-api`. No CORS header is ever sent. |
| Why `SameSite=Strict` is not enough | Another port on `127.0.0.1` is the same site, and cookies ignore ports. The `Origin` check is the defence there and must not be relaxed for this route. Apps in one registry share an origin, so the cookie path does not isolate them from each other; that is already true of `/api/operations`. |
| Expiry | No session is 401 `DENIED` before the body is parsed. The host asks the session again before and after each operation, so a read whose session ends midway returns no rows and a change that may have run reports `unknown`. Nothing renews a session. On 401 the page drops its rows and sends the person back to the desk to choose an identity. |
| Logout | The server forgets the session, so a copied cookie stops working at once. Choosing another identity does the same to the old session. The page discards answers that arrive after either. |
| Same rows | Both routes call `host.invoke` with the actor from the same cookie, and the database applies the same row rules. Page sizes differ (GraphQL returns at most 13), so the promise is the same rows in the same order across all pages. A hidden row and a missing row look alike on both. |
| Same refusals | The HTTP status may differ; the meaning may not. The mapping is below. |

| API outcome | GraphQL | Today |
| --- | --- | --- |
| `denied` | `DENIED` | matches |
| `invalid` | `INVALID` | matches, except `invalid_inputs`, which becomes `BUSY` |
| `precondition_failed` | `PRECONDITION_FAILED` or `CONFLICT` | **wrong for a stale edit or decision: `stale_or_denied` becomes `BUSY`** |
| `uncertain` | command status `unknown` | matches |
| `unavailable` | `BUSY` or `LIMIT_EXCEEDED` | matches |

The stale case was reproduced on 2026-12-12 with the in-memory table: the API answered 409
`precondition_failed`, GraphQL answered `BUSY`. `BUSY` tells a person to try again when they
must look again. Job 1 fixes it before any page uses the route. GraphQL adds its own
refusals for the request itself: `LIMIT`, `RESPONSE_TOO_LARGE` and `API_MISMATCH`.

GraphQL has no way to check an earlier change. After a lost answer or `unknown`, the page asks
`POST /api/operations/{operation}` with `phase: "observe"`, the original key and the original
inputs. It never sends the change again under a new key.

## 3. How the client is generated

**Schema.** The desk's schema moves to one committed file,
`examples/approval-desk/src/approval_desk/schema.graphql`. The application passes its text in
`GraphqlExposure.schema`; the host builds the served schema from that text and refuses to start
when a field its resolvers need is missing. The client is compiled from the same file, so
no export step or running server is needed. When a `lintel.prepared-api/5` document can
describe the desk, its schema replaces this file and the rest stays.

**Identity.** `api_digest` becomes the SHA-256 of the schema file's exact bytes. An open page built
against another schema then gets 412 `API_MISMATCH` before anything runs, and asks the person
to reload. The digest covers the schema, not limits or row rules.

**Generator.** The Relay compiler, pinned at 21.0.1, reads `web/documents.ts` and writes one
typed file per operation to `web/generated/`. Those files are committed. The page
imports them and sends their query text with a small `fetch` function. It does not import
`documents.ts` or load `relay-runtime`.

Tried in a scratch directory on 2026-12-12 against today's schema: the list query and
submit change compile, `tsc` 7.0.2 and `oxlint` 1.91.0 pass, `tsc` rejects a field that was
not selected, and the `bun build` output does not contain `relay-runtime`. Relay's `@connection` is
**refused**: the desk schema has no `edges.cursor`, `hasPreviousPage` or `startCursor`. So paging
is a plain query with `after`, and Relay's store, fragments and global IDs are not part of this slice.

**Drift.**

| Change | Caught by |
| --- | --- |
| A selected field is removed or renamed | `relay-compiler --validate` fails in `scripts/check.py` |
| A document, or a generated file, is edited, stale or left over | the same command (each was tried) |
| Any schema byte changes | `scripts/graphql_client.py --check` compares the digest the page sends |
| The server's resolvers no longer fit the schema | the host refuses to start |
| A page from an older build is still open | 412 `API_MISMATCH` |

**What lives where.**

| Part | Home |
| --- | --- |
| Mount, guard, session lookup, limits, resolvers | `batten-local` |
| Refusal mapping | `batten-lintel` |
| Schema, documents, generated files, page | `examples/approval-desk` |
| Generate and check command | `scripts/graphql_client.py` |
| `fetch` function (`web/graphql.ts`) | the example for now; it moves to a package with the browser client on the [roadmap](../../../../ROADMAP.md), when a second app needs it |

The resolvers know only the desk's five operations. They stay that way until the prepared document
replaces them; this design does not make them general.

## 4. Build plan

One pull request each, in this order. "Small model" means one step, given this document.
Every job updates the README, contract, roadmap, changelog and `docs/services.json` text it makes false.

| # | Job | Files | Tests that prove it | Small model |
| --- | --- | --- | --- | --- |
| 1 | Map an unknown refusal code by its status: `denied`, `invalid` and `precondition_failed` keep their meaning, the rest stay `BUSY` | `packages/batten-lintel/src/batten/lintel/_failure.py` | `tests/local/test_approval_graphql.py`: for each table outcome, API and GraphQL agree by the table in section 2. The stale case fails without the fix | Yes |
| 2 | Move the mount to `/api/graphql` | `packages/batten-local/src/batten/hosting/local/_graphql_route.py`; the paths in the three `test_approval_graphql*.py` files | New `tests/local/test_graphql_browser_session.py`, logging in over HTTP and letting the client's cookie rules decide: a read works; foreign, other-port and missing `Origin` are 403 and never reach the table; expired, logged-out and replaced sessions are 401; a session ended during a read returns no rows; the old path is 404. Extend the PostgreSQL test in `test_approval_graphql_install.py`: for two people, all pages hold the same rows as the API | Yes |
| 3 | Schema file and its digest | `graphql.py` and `_graphql_route.py` in `batten-local`; `exposure.py` and new `schema.graphql` in the example | The digest equals the file's SHA-256; a digest that does not match the text and a schema missing a resolver's field both refuse at start; a one-byte change gives 412 to the old digest; the installed wheel serves it (existing integration test) | No: changes a public type and start-up refusal |
| 4 | Generator and drift check | `package.json` and `bun.lock` (`relay-compiler` 21.0.1, `@types/relay-runtime` 20.1.1, development only); new `relay.config.json`, `web/documents.ts`, `web/schema-digest.ts` and `web/generated/` in the example; new `scripts/graphql_client.py`; `scripts/check.py` | New `tests/boundaries/test_graphql_client.py`: the tree is current; in a copy, a removed field, an edited generated file and a changed digest each fail. `bun run typecheck` and `lint` pass | Yes |
| 5 | Page that reads: list, next page, one request | New `web/graphql.ts`, `web/requests.html` and `web/requests.ts`; `scripts/prepare_approval.py` (bundle the second page) | New `tests/apps/graphql.spec.ts` in a real browser: log in on the desk, open `/assets/requests.html`, see the same rows as the API for two people; expiry clears the rows; a late answer after an identity change is discarded; without the extra the page says GraphQL is not installed | Yes |
| 6 | Page that changes: submit, edit, decide | `web/requests.ts`, `web/requests.html`, `web/documents.ts`, `web/generated/` | Same browser file: a stale decision asks the person to look again; a lost answer keeps the key across reload, is checked through the API and leaves one row, not two | No: lost answers and identity changes interact |

`scripts/check.py` and `bun run test:native` already run in CI, so no job edits a workflow. The
Relay compiler is a 118 MB install because it carries every platform; each fresh
`bun install` pays that. `scripts/check_tree_size.py` allows 6,000,000 tracked bytes and about 49,000
are left; five generated files take under 20,000, so job 4 fits but leaves little room.

Out of scope: the Databricks host (it mounts no GraphQL route), relationships between records (the desk
has one record type), subscriptions, and the Relay store.

## 5. Owner decisions

1. **Remove `/graphql` when `/api/graphql` arrives?** Recommended: yes. No package is published yet, and
   one address means one thing to protect. Scripts that send the cookie themselves must change the address.
2. **Use Relay's compiler only, without its browser library, for this slice?** Recommended: yes. It gives
   typed operations now and adds no third-party code to the page (UI-11). UI-13 stays partly met: the store,
   fragments and global IDs wait for the prepared document.
3. **Build a second page, and leave the desk page on the API?** Recommended: yes. The default install has no
   Lintel, so a desk that needs GraphQL would break in the README quickstart.
