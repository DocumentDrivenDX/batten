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

# SD-009: Reading through GraphQL in the browser, with a generated TypeScript client

**Status**: Slice 1 is built: all seven jobs in section 6. Slices 2 and 3 are not. "Today"
means behaviour run on 2026-12-12, before job 1, with the desk's in-memory table.

## 1. Scope

The first slice is read-only, on the local host. A page reads requests through GraphQL after a normal
login. Changes keep using `POST /api/operations/{operation}`, which already reports conflicts and
recovers a lost answer. The route still serves its three changes to scripts, as CONTRACT-016 says;
the generated client has none.

UI-13 (FEAT-002) is met in three slices:

| Slice | Adds | Accepted when |
| --- | --- | --- |
| 1, this design | Typed reads | The tests in section 6 pass |
| 2 | Typed changes, and a query that checks an earlier change by its key | In a browser: a stale decision asks the person to look again; a lost answer keeps its key across a reload, is checked and leaves one row; a change made after the identity changed is refused |
| 3 | Relationships, global IDs and Relay's store, from a `lintel.prepared-api/5` document | Lintel's US-004 criteria pass on an app with two related record types |

## 2. Address and identity

**Choice: serve the same GraphQL app at `/apps/<slug>/api/graphql`, and stop serving
`/apps/<slug>/graphql`.** The login cookie covers `/apps/<slug>/api`, so it reaches the new address
with no change to login. Widening the cookie would send it with every page and asset.

- **Exact address.** `/api/graphql` answers directly. Today the address without a slash answers 307 to the
  one with a slash; that reverses, and only `/api/graphql/` redirects. The old address is 404, with
  no redirect, because many clients do not resend a POST.
- **Clients that keep their own cookie** change the address and nothing else: the same `batten_local`
  cookie, `Origin` and `x-lintel-api`. A standard cookie jar now works, so they need not copy the
  cookie by hand.
- **Forged requests.** The existing guard refuses a non-GET request whose `Origin` is missing or not exact.
  `SameSite=Strict` alone is not enough: another port on `127.0.0.1` is the same site. GraphQL stays
  POST and JSON only, and no CORS header is sent.

**Two tabs.** Tabs of one app share one cookie. A login in another tab ends the old session and a logout
ends it with no replacement. Today the first tab then acts as the new person without knowing. The rule:
a page sends `x-batten-actor` with the identity it is showing, on GraphQL and on
`/api/operations`. If the session belongs to someone else, the answer is 409 `ACTOR_CHANGED` and nothing
runs. An empty or repeated header is refused the same way. The header can only refuse, never grant;
callers that omit it see no change. On 409 or 401 (403 `denied` from the API, if the person did change)
the page drops its rows, asks `/api/session` who is signed in, and discards late answers. A first send that got
409 was not saved, so the page forgets it; a refused check of an unconfirmed change keeps it.

Both pages ask again as soon as the tab becomes visible, also while a change is in flight. Until the host
answers they hide the rows, the detail, the name and the forms, and draw no answer; they ask again every two
seconds if it does not. If it is the same person,
everything comes back, half-written forms included, and held answers are drawn. If not, the page clears and drops them.
The definite answer to a change that was sent is then kept with its key in the sender's stored record, and shown when
they return; nobody else is shown it. A tab that stays visible may show old rows until its next request.

**Two apps.** Each app has its own cookie and its own sessions, so logging in or out of one does not affect
the other. They are not isolated: apps in one registry share an origin, so a script in
one can call another with its cookie, or log in as any configured person, since local login has no
password. A registry must hold only apps that trust each other; `LocalRuntime` serves one app.
Isolation needs separate origins and is not part of this design. Two hosts
on different ports do share a cookie if their app has the same slug: the later login signs the other out.

## 3. Limits

Checked in this order, each before the next costs anything:

| Step | Limit | Refusal |
| --- | --- | --- |
| `Origin`, then session, then `x-batten-actor` | Exact; signed in; that person, if sent | 403; 401 `DENIED`; 409 `ACTOR_CHANGED` |
| Digest, then body | `x-lintel-api` matches; body within `max_body_bytes` | 412 `API_MISMATCH`; 400 `INVALID` |
| Parse | 500 tokens, through the parser's own `max_tokens` | 400 `LIMIT` |
| One flat pass over the parsed document | 8 arguments on a field, 16 in all, 16 variables | 400 `LIMIT` |
| Walk of the selection | depth 7, 8 aliases, 32 steps; every field, fragment use and inline fragment is a step | 400 `LIMIT` |

Today a fragment use costs nothing. A signed-in caller's 739-byte query held the host for 2.2
seconds, and each extra fragment doubles that. A wrong digest did not stop it, because
the digest is checked after the walk. Job 1 fixes this and should not wait for the rest.

**Introspection is off everywhere, with no setting:** `__schema` and `__type` are 400 `INVALID`;
`__typename` works. This is for a smaller surface, not secrecy: the schema is a file in the repository.

## 4. What an answer may contain

**A read is whole or refused.** If any part of a query is refused or fails, `data` is null and the first
refusal is the only error.

**Last session check.** After a query finishes and before its answer is sent, the host resolves the cookie
again. If it no longer gives the same person, the answer is 401 `DENIED` with no data. A session that ends after this check cannot recall
the answer. Changes skip it: a 401 after a saved change would look like "nothing
happened", and the host already reports `unknown` for a session that ends during one.

**Same rows as the API.** Page sizes differ (13 and 50), so the promise is the same rows in the same order
over all pages. A fixed dataset on PostgreSQL proves it: 53 requests by Alex and 2 by Casey, with
fixed keys and so fixed IDs.

| Case | Expected from both |
| --- | --- |
| Alex, Casey and Blake (reviewer) page to the end | Identical ordered lists, no repeats: 53, 2 and 55 rows |
| Casey asks for Alex's request; Casey asks for an ID that does not exist | Identical answers: no row, no error |
| Two reads in one query, the second refused | No rows, one error |

**Same refusals.** The API's `status` is the meaning; its `code` and the GraphQL code are names for it.

| API status | API codes | GraphQL code |
| --- | --- | --- |
| `denied` | `denied`, `DENIED`, `authority_revoked` | `DENIED` |
| `actor_changed` | none | `ACTOR_CHANGED` |
| `denied` | `not_admitted` (the host is stopping) | `API_MISMATCH` |
| `invalid` | `invalid`, `INVALID`, `invalid_inputs` | `INVALID` |
| `precondition_failed` | `stale_or_denied`, `PRECONDITION_FAILED` | `PRECONDITION_FAILED` |
| `precondition_failed` | `CONFLICT` | `CONFLICT`, same meaning |
| `unavailable` | `limit_exceeded`, `deadline_exceeded` | `LIMIT_EXCEEDED` |
| `unavailable` | any other | `BUSY` |

## 5. Schema and generated client

**Schema.** It moves from a string in `batten-local` to one file in the example,
`src/approval_desk/schema.graphql`, passed to the host as `GraphqlExposure.schema`. The host refuses to start
unless each of the five operations has exactly the arguments, argument types and return type its
resolver expects.

**Compatibility promise.** `api_digest` becomes the SHA-256 of the file's bytes. A client works with exactly the
schema it was built from. Any change, even an added field, gives an older client 412 before anything runs;
a page then asks the person to reload, and a script takes the new digest from the README. The digest
does not cover limits or row rules.

**Compiler.** Relay's, pinned at 21.0.1 and used only when building, because UI-13 names Relay and slice 3
can keep the same documents; no Relay code reaches the page.

It reads `web/documents.ts` and writes one typed file per query to `web/generated/`, which is committed. After editing the schema or documents, run `uv run python scripts/graphql_client.py`
to regenerate the queries and schema digest.
A small `fetch` function in `web/graphql.ts` sends the text. This was tried on today's
schema: both reads compile, `tsc` and `oxlint` pass, and the bundle holds no `relay-runtime`.
Relay's own paging is refused because the schema has no edge cursors, so paging passes `after`.

**Proof in CI**, in jobs that already run on every pull request:

- *Current*: `scripts/check.py` runs `scripts/graphql_client.py --check`. It fails when a selected field is gone,
  a document or generated file is edited, stale or left over, the page's digest differs from the schema,
  or a document contains a change.
- *Installed*: an integration test starts the wheel that `prepare_approval.py --lintel` installed, fetches the
  page's script, finds the generated query text and digest in it, and sends exactly those to the
  running host.

The example keeps the schema, documents, generated files and page. `batten-local` keeps the route, limits
and resolvers, and `batten-lintel` the refusal names. `web/graphql.ts` moves to a package with the
browser client on the [roadmap](../../../../ROADMAP.md) when a second app needs it.

## 6. Jobs

One pull request each, in order; each corrects the documents it makes false. Sizes are estimates of
tracked bytes added. Keep large generated files out of git: `scripts/check_tree_size.py` caps each
tracked file at 250,000 bytes and all tracked data files together at 1,500,000 bytes.

| # | Job | Files | Tests that prove it | Size | Small model, one step |
| --- | --- | --- | --- | --- | --- |
| 1 | Limits and introspection (section 3) | `_graphql_guard.py`, `_graphql_route.py` | `tests/local/test_approval_graphql.py`: each limit at and over its value; 20 doubling fragments are refused within 32 steps, counted, not timed; `__schema` refused, `__typename` served; a wrong digest is refused before parsing | 3,000 | Yes |
| 2 | New address only | `_graphql_route.py`; example README; the addresses in `tests/local/test_approval_graphql*.py`, including `_graphql` in the install test | New `tests/local/test_graphql_browser_session.py`: log in over HTTP and read with a standard cookie jar; `/api/graphql` gives no redirect; both old addresses are 404; a foreign, other-port or missing `Origin` is 403 and reaches no table | 3,000 | Yes |
| 3 | Schema file, start-up checks, compatibility promise | `graphql.py`, `_graphql_route.py`; the example's `exposure.py` and `schema.graphql` | The digest is the file's SHA-256; a missing field, an extra or missing argument, and a wrong type each refuse at start; one changed byte gives the old digest 412 | 5,000 | No: changes a public type |
| 4 | Equal behaviour (section 4) | `batten/lintel/_failure.py`, `_graphql_route.py` | Every row of the refusal table, API beside GraphQL; a session ended before, between and after two reads gives 401 and no rows; the dataset cases, in the PostgreSQL install test | 8,000 | No: order of checks matters, and changes must be exempt |
| 5 | `x-batten-actor` | `asgi/_routes.py`, `_graphql_route.py`, `web/api.ts`, `web/app.ts` | Log in as Alex, then Blake: Alex's header gets 409 on a read and a change, and no table is reached; no header works as before; a browser test with two tabs | 4,000 | Yes |
| 6 | Generator and its check | `package.json`, `bun.lock`, `scripts/graphql_client.py`, `scripts/check.py`; the example's `relay.config.json`, `web/documents.ts`, `web/schema-digest.ts`, `web/generated/` | `tests/boundaries/test_graphql_client.py`: the tree is current; in a copy, each failure listed under *Current* fails | 11,000, of which 7,700 generated | Yes |
| 7 | Read-only page | `web/graphql.ts`, `web/requests.html`, `web/requests.ts`; `scripts/prepare_approval.py` | `tests/apps/graphql.spec.ts`: list, next page and one request for two people; expiry and a login in another tab clear the rows; a late answer is discarded; without Lintel the page says so. Also the *Installed* test | 9,000 | No: late answers and identity changes interact |

The page is `/apps/approval-desk/assets/requests.html`. It links to the desk for login and changes.
The two pages share `web/api.ts` and `web/view.ts`. On 412 the page asks the person to reload once; it never
reloads itself. No job
edits a workflow. Each fresh `bun install` grows by 118 MB, because the compiler ships for every platform.

## 7. Owner decisions

1. **Remove `/graphql` in job 2?** Recommended: yes. Scripts must change one address, and no package is
   published yet.
2. **Add the read-only page as a second page, and leave the desk page as it is?** Recommended: yes. People
   would see a new page. The default install has no Lintel, so a desk page that needed GraphQL would break there.
