# Batten local host

`novirhyza-batten-local` supplies the local host (`batten.hosting.local`) and the UMF/Weft
table provider on PostgreSQL 18 (`batten.umf_postgres`). The root README shows how to run
the example app on it. Local identities are loopback development stubs.

## Optional Lintel GraphQL exposure

Install the extra to host a GraphQL read and command API over operations a host already
admits:

```sh
pip install "novirhyza-batten-local[lintel]"
```

From a checkout, `uv run python scripts/prepare_approval.py --lintel` always
builds `lintel-api` and `umf-access-generated-executor` from the two commits CI
pins and installs those wheel files, so the package index cannot supply either
one. Without `--lintel`, the approval install is unchanged and does not mount
GraphQL.

The extra pins `novirhyza-batten-lintel==0.1.0a3`, `lintel-api==0.1.0a8` and
`umf-access[generated]==0.10.18`. It adds two import paths and nothing loads them unless you do:

| Import | Public names |
|---|---|
| `batten.lintel` | `ExposureConfig`, `ExposureOperation`, `ExposureRecordRoot`, `ConnectionAdmission`, `LintelExecution`, `prepare_connection_admission` |
| `batten.lintel.asgi` | `HostScopeIngress` |

What to know before using it:

- `LintelExecution(host, config, native, generated=..., connection_admission=...)` takes an
  existing `batten.runtime.Host`, an `ExposureConfig` and a verified native table artifact.
  Every request goes through the host's admission, permission and audit gates; the adapter
  does not call a table provider directly.
- `ExposureConfig` pins the application artifact, the API and source digests, the exposed
  operations and the capability pins. Record roots need a verified generated executor, and
  API connections need explicit record roots; otherwise construction raises `ValueError`.
- `HostScopeIngress(host, api_digest=..., resolve_actor=..., max_response_bytes=...)` gives
  an independently mounted Lintel router a host-owned request scope. It refuses an empty
  API digest or a response bound below one byte.
- The approval desk sets `LocalApplication.graphql` (`GraphqlExposure` and
  `GraphqlOperation`, public on `batten.hosting.local`). With the extra installed,
  the host mounts `/apps/approval-desk/api/graphql` for `list`, `get`, `submit`,
  `edit` and `decide`. `source_digest` is the SHA-256 of that operation inventory,
  not a Weft or UMF artifact. `schema` is the bytes of the GraphQL schema file;
  clients send its SHA-256 in `x-lintel-api`. The session cookie stays on `/apps/approval-desk/api`.
  The GraphQL body uses the host's `max_body_bytes`. A query is refused past 500
  tokens, 8 arguments on a field, 16 arguments in all, 16 variables, depth 7,
  8 aliases, or 32 steps; each field, fragment use and inline fragment is one
  step. `__schema` and `__type` are refused; `__typename` is served. The route
  still opens a selected session with the
  ingress pin `request-snapshot-1`. That pin is not a database snapshot. The desk
  does not freeze a page: `get` calls `get_request`, and `list` returns at most
  13 rows so the page fits in 16384 bytes. Edges have no cursor. `endCursor` is
  the one table continuation. HTTP operations stay plain strings in,
  `{recovered, durability}` out. `{string: ...}` is accepted only on a GraphQL
  scope.
  A prepared API document and a TypeScript Relay client are not built (see the
  [roadmap](../../ROADMAP.md)). The tests under `tests/runtime/` exercise the
  adapter against fixtures; `tests/local/test_approval_graphql.py` exercises the
  mounted route against an in-memory table.

The adapter's promises are in
[CONTRACT-016](../../docs/helix/02-design/contracts/CONTRACT-016-lintel-exposure.md). Its status is tracked in
[docs/services.json](../../docs/services.json).
