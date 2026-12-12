# Batten Lintel adapter

`batten.lintel` exposes prepared GraphQL APIs through Batten's Host. The
application configures its actor resolver and mounts the Lintel router with
`batten.lintel.asgi.HostScopeIngress`. The approval desk does that through host
composition: set `LocalApplication.graphql` and, when this extra imports, the
local host serves `/apps/approval-desk/api/graphql`. That route is a desk SDL over
`LintelExecution`, not a prepared API from `create_router`. Its body uses the
host's byte cap. A query past depth 7, 8 aliases, or 32 fields is refused.
The desk does not freeze a page: `get` calls `get_request`, and `list` returns
at most 13 rows. Edges have no cursor; `endCursor` is the one continuation.
That is not a database transaction.

Install `novirhyza-batten-local[lintel]` for the PostgreSQL host. For D1,
install `novirhyza-batten-lintel[d1]` and compose a D1 execution provider.
The D1 extra selects the Lintel 0.1.0a8 candidate, which admits the D1 read
profile in prepared API 3. Neither
`novirhyza-batten-lintel` nor `lintel-api` 0.1.0a8 is published to PyPI (it has
0.1.0a1, 0.1.0a6 and 0.1.0a7), so the D1 install works only from this
repository's wheels plus a `lintel-api` wheel built from the `DocumentDrivenDX/lintel`
ref pinned in `.github/workflows/ci.yml`. D1 deployment consumes the prepared API and read
artifact, each independently pinned at build time.

For D1, define `D1ExposureRecordRoot` entries for the prepared Record
lookups. Derive the Host's selected capability pins with
`d1_selected_capabilities`. Supply the admitted D1 artifact and API to
`LintelExecution`. The Host continues to authorize and audit every dispatched
Record operation.
