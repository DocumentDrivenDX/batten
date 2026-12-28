# Approval desk

A working local Batten application: submit and edit a request, inspect the current
revision, and let a different person approve or reject it. Alex and Casey are
requesters; Blake is an independent reviewer who can also submit requests.
All identities and data are fabricated.

Who may decide is data: `decide` acts on a `request`, and the model seeds one row that lets
the group `reviewers` decide every request
([CONTRACT-035](../../docs/helix/02-design/contracts/CONTRACT-035-resource-entitlements.md)).
A row for one person names their permanent id, not their login, and a seed set cannot hold one:
write it after the host opens (`LocalRuntime.person_id(login)` gives a fixture person's id).

From the repository root, with Python 3.13, uv, Bun and Just installed:

```sh
uv sync --frozen --all-packages
bun install --frozen-lockfile
just approval-prepare
just approval-init
just approval
```

Open the registry at <http://127.0.0.1:8820/>, choose **Approval desk**, then
choose a local identity. The app lives at `/apps/approval-desk/`; the Batten brand
returns to the registry. Registered apps supply a title, description and packaged
thumbnail, with separate API and cookie paths. Use separate browser
profiles to inspect a request as Blake and then edit it as Alex. Blake's stale
decision is refused; refresh and inspect before deciding again. A lost mutation
response retains its original key; **Check original outcome** queries the native
receipt rather than silently creating another command. Until that is settled the
change, with its text, stays in the browser's `localStorage`. The page shows it only
to the person who sent it, but anyone using the same browser profile can read it.
This is a local demo: nothing isolates that storage.

`approval-init` explicitly creates a new dedicated PostgreSQL 18 pgserver cluster
under `.local/approval`. It refuses an existing data directory. Ordinary startup
verifies the installed model and native schema head; it never creates roles or
migrates tables. Restarting preserves requests and native receipts; local login
sessions must be established again. `local.toml` supplies typed limits and port.
No application environment variables or cloud credentials are needed.

`just approval-prepare` bundles the TypeScript app, builds the Batten wheels from
this checkout and installs them with their dependencies into
`.cache/approval-runtime`. Serving and calling the app do not install anything.
That install leaves Lintel out, so `/api/graphql` is not mounted. Opt in with
`uv run python scripts/prepare_approval.py --lintel`. It installs
`novirhyza-batten-local[lintel]` into the same runtime. The script always
builds `lintel-api` and `umf-access-generated-executor` from the two commits
CI pins and installs those wheel files, so the package index cannot supply
either one.

That command needs git and a network. The pinned projects build as Python
wheels, so Rust is not required. A fresh checkout needs `just approval-init`,
then `just approval`. If
`.cache/quality-lintel` or `.cache/quality-umf` is left behind and is not a
git checkout, delete that directory and run the command again. A checkout
that stopped during fetch continues when you run it again. Running the
script without `--lintel` leaves Lintel in an existing
`.cache/approval-runtime`. Delete that directory and run the script again
to install without it.

With Lintel installed, <http://127.0.0.1:8820/apps/approval-desk/assets/requests.html> lists
the requests you may see and reads one at a time, through GraphQL. It changes nothing;
sign in and make changes at the desk. Without Lintel it says so. Its queries are in
[documents.ts](web/documents.ts); after editing them or the schema, run
`uv run python scripts/graphql_client.py`.

With the `lintel` extra installed, the same host serves GraphQL at
`/apps/approval-desk/api/graphql` for list, get, submit, edit and decide. The
session cookie path is `/apps/approval-desk/api`, which now covers that address,
so a normal cookie jar carries `batten_local` after login and there is no need
to hand-copy the cookie. Send the header `x-lintel-api` equal to the SHA-256 of
[schema.graphql](src/approval_desk/schema.graphql):

```text
4cb4c7e34293ef0c0988adec8fafd7c7658d5ec7eec6e7d3bedbf747b19d62f0
```

A browser page also sends `x-batten-actor`, the identity it shows (`alex`), here and on
`/api/operations`. If another tab has signed in as someone else, the answer is 409
and nothing is saved. Scripts can leave it out.

A client takes that file from the release the host runs and hashes its raw bytes.
On 412, load the new file or rebuild the client. See
[the promise](../../docs/helix/02-design/contracts/CONTRACT-016-lintel-exposure.md#normative-surface).
The body stops at the host's
`max_body_bytes`. A query is refused past 500 tokens, 8 arguments on a
field, 16 arguments in all, 16 variables, depth 7, 8 aliases, or 32 steps;
each field, fragment use and inline fragment is one step. `__schema` and
`__type` are refused; `__typename` is served. The route opens a selected session with the ingress pin
`request-snapshot-1`. That pin is not a database snapshot. The desk does not
freeze a page: `get` calls `get_request`, and `list` returns at most 13 rows
so the page fits in 16384 bytes. Edges have no cursor. `endCursor` is the one
table continuation, and the next page sends it with the same page size. If the
row at that key is gone, the next page still starts after the key. The next
request sees later commits. HTTP operations
still take plain strings only, including on a host that has hooks.
`{string: ...}` is accepted only on a GraphQL scope. A client for changes
is not built.

The installed CLI uses the same host, identity, business operations and native
tables as the browser:

```sh
.cache/approval-runtime/bin/python -I -m approval_desk.cli call --actor blake --operation list
```

The authoritative declaration is
[approval.umf.json](model/approval.umf.json).
Original UMF owns records, row permissions, queries, conditional commands and
receipts; Weft owns SQL planning. App procedural hooks validate public inputs and
map outcomes through Batten's table port. The UI is an authored TypeScript DOM
application; it does not claim a declarative UI engine or ux-builder integration.

## Run with deployment documents

The local example accepts a directory with `application.umf.json`,
`host.umf.json`, and `environment.umf.json`. These use the proposed
[Batten deployment vocabularies](../../docs/helix/guide/developer/deployment-schemas.md).
The composition pins the packaged Approval Desk model. It names one required
`batten.data.relational/1` capability. The host selects the
`batten.local.postgres` provider, the `local:approval-desk` resource and
the same settings fields as `local.toml`. The environment pins the model,
composition and host, and may override the PostgreSQL binding for the exact
consumer and requirement. The [integration fixture](../../tests/local/test_deployment.py)
shows how to generate the documents and compute their pins.

The loader supports the example's local fixture users and an explicit
`access.use` list. It checks the installed fixture distribution versions
against the host's cohort pin. It refuses hooks, role remapping, secret
bindings and publication approval policies. Once the documents are prepared,
initialize a fresh data directory and invoke a read through the installed CLI.

```sh
.cache/approval-runtime/bin/batten-approval init --deployment ./deployment --data .local/approval-deployment
.cache/approval-runtime/bin/batten-approval call --deployment ./deployment --data .local/approval-deployment --actor alex --operation list
```

Use an environment that includes `user:alex@example.org` in `access.use` for
that call. The CLI checks the pins and bindings before starting PostgreSQL.

Browser scenarios (Playwright, real PostgreSQL 18 through pgserver):

```sh
node node_modules/playwright/cli.js install chromium
just approval-test
```

This preview has one table of requests, one of entitlements, bounded queries, one local host and loopback
stub login, which is a development facility. It is not a production deployment.

For UI or procedural-hook edits after the initial platform preparation, stop the
local host, run `just approval-refresh`, then `just approval`. This rebuilds only
the app wheel against the prepared platform cohort. Model changes still require
an explicitly initialized matching database; startup does not migrate existing
data. The registry is composed from explicit `AppListing`/ASGI app entries using
`batten.asgi.create_registry`; configured entries supply their own app bindings.

## Assistant (Tether)

`approval_desk/agent.py` declares the desk's assistant (SD-010 section 3): it lists and reads
requests, and offers `decide` only while a request from someone else awaits the signed-in
reviewer (the `awaiting_me` fact), with `decide` behind the reviewer's approval. The module is
plain settings and imports no Tether. `batten.tether.AgentRuntime` serves it, and
`tests/agent` runs it against Tether's scripted model. No live model is bound by default.

`web/assistant.html` (served at `/apps/approval-desk/assets/assistant.html`) is the assistant's
page. It needs a host that mounts the agent API (`batten.tether.mount_api`) and binds the
`assistant` alias, as `tests/apps/agent_host.py` does with a fabricated model for the browser
scenarios; `batten-approval serve` binds none, so the desk does not link to it.

`agent-evals.jsonl` holds the assistant's evaluation cases; `batten.tether.run_cases` replays
them on `agent-evals.cassette.jsonl`, a Tether cassette recorded once from fabricated desk data
by `tests/agent/desk_evals.py`, and skips the case that needs a live model.
