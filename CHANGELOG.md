# Changelog

All distributions share one version and one `v*` tag. Versions before 0.1.0a3 were
separate GitHub prereleases (`runtime-v*`, `storage-v*`).

## Unreleased

- `batten.databricks.volumes`: an object-storage adapter over the Unity Catalog Files API 3.0, with an `http.client` transport and `volumesBinding` resolver in the Databricks host package, a fake Files API, shared storage conformance over `local` and the fake, an operator sweep for orphaned uploads, and probes P1 to P14. The signed-in person's token is the default credential. Not run against a workspace; conditional writes stay refused until the probes prove them.
- Object storage is wired into `HostCapabilities` on the local host and the deployed Databricks host: a `storage` setting (one requirement per resource), a `StorageBindingConfig` of providers, `context.storage(resource)`, and the permission key `storage/resource/{resource}` checked on every call and continuation. A provider whose profile does not cover the request is refused at admission. The lab declares an `attachments` resource and runs its feature tests against the local provider.
- Network egress refuses a name whose DNS answer is private, loopback, link-local, metadata or an IPv4-mapped form of one, on every host, and connects to the address it checked (`batten.network.egress.address`; a local operator can set `allow_private_hosts`). One deadline now covers the whole request and a timeout is `egress_limit`. The Databricks host has `egress_binding()`; tested with fakes only, not run on a workspace.
- The deployed Databricks host builds `HostCapabilities` and runs operator-supplied hooks, with the permission ledger as the gate. It admits hooks named by operation and declared secrets, connections, ontology, governed data, model, jobs and schedules, and refuses anything else, a ledger that is not durable and the local default-allow policy. `DatabricksIdentity` is the Databricks identity provider and hands a person's own token to governed data. The host composition is shared with the local host as `batten.capabilities.compose`. Tested with fakes only; nothing ran against Databricks, and without a PostgreSQL ledger store a deployed host with capabilities cannot start yet.
- Local default-allow for the permission ledger: `default_allow` approves every request as `local-default`, recorded in the log; a ledger with the normal policy refuses it; a local profile's `permissions` section turns it on.
- Graph writes, ontology reads and invocations and service use are separate permission requests checked on every call, like the other capabilities.
- A checked service inventory (`docs/services.json`, `docs/SERVICES.md`, the microsite's Services
  page) and a request process for new services.
- Capabilities an application declares and the operator binds: secrets and network egress wired
  into the host (egress refuses every host the operator has not approved, and a secret goes only
  to hosts paired with its purpose); scheduled jobs and background runs; notifications;
  messaging; realtime channels; graph data; governed data; vector search; AI models; platform
  assets; service binding; and the headless browser client (no sandbox provider yet).
- `batten.permissions`: an append-only, hash-chained ledger of permission requests, decisions and
  grants with no self-approval, roles by risk class and revocation. The host refuses an
  application until its required permissions are approved and checks the ledger on every call.
- Secrets and network egress contracts renumbered to CONTRACT-028 and CONTRACT-029; they
  collided with CONTRACT-014 and CONTRACT-015.
- The microsite renders lists, tables and code and publishes every capability guide; the docs check
  fails on broken links, duplicate contract IDs, stale generated tables and unpublished guides.
- CI runs the `check` job on Python 3.11 and uses `ty` for type checking.
- UMF 0.10.15: `umf-core`, `umf-codegen` and `umf-access` move to the unified 0.10.x line
  (from 0.10.8, 0.10.8 and 0.1.0.dev8). Ranges are now `umf-access>=0.10.15,<0.11` and
  `umf-codegen>=0.10.15,<0.11`; the `lintel` extra pins both exactly. CI builds the generated
  executor from the `umf-v0.10.15` source and no longer builds `umf_access` from source.

## 0.1.0a3 - 2026-11-11

First release from PyPI.

- One version for every distribution; one `v*` tag; tag-driven release workflow with
  trusted publishing to PyPI, a fresh-venv install smoke test and a GitHub Release.
- Seven wheels became three plus the example: `novirhyza-batten` (contracts, runtime,
  tables, ASGI; the `batten.*` import paths are unchanged), `novirhyza-batten-storage`,
  `novirhyza-batten-local` (local host and UMF/Weft provider) and
  `novirhyza-batten-approval-desk`. The old `novirhyza-batten-{contracts,runtime,tables,asgi,umf-postgres}`
  names were never published to PyPI.
- Python 3.11 to 3.13 supported (tested in CI); the workspace was 3.13 only.
- Dependency ranges instead of exact pins: `umf-codegen>=0.10.8,<0.11`,
  `umf-weft>=0.4.57,<0.5`, `umf-access>=0.1.0.dev8,<0.2`, `psycopg>=3.3.7,<4`,
  `pgserver-pg18>=18.6.1,<19` (still installed from its GitHub release until it is
  on PyPI).
- Removed the unimplemented reference-app specifications, evidence and verification
  files, and the ratchet gates; added unit tests for contracts, runtime, ASGI, the
  UMF provider and the local host; CI runs on Linux for every pull request.
- Optional `lintel` extra on `novirhyza-batten-local` hosts the Lintel task board (GraphQL) on generated PostgreSQL; it pins `lintel-api==0.1.0a6`.
- The approval UMF model now lives in `examples/approval-desk/model/`.

## 0.1.0a2 (runtime-v0.1.0a2, 2026-11-03)

- UMF codegen and core 0.10.8; Weft SQL compiler moved from `weft-sql` 0.4.54 to
  `umf-weft` 0.4.57; psycopg 3.3.7.
- TypeScript 7 and Oxlint for the browser tooling; the same two Playwright scenarios.

## 0.1.0a1 (runtime-v0.1.0a1, 2026-11-02)

- First runnable local application: approval desk and a visual app registry, with
  contracts, runtime, table port, UMF/PostgreSQL adapter, ASGI transport and local
  host as separate wheels.
- Submit, edit, approve and reject requests through UMF tables and Weft on PostgreSQL 18;
  a lost mutation response is recovered from its original native receipt.

## storage 0.1.0a1 (storage-v0.1.0a1)

- `novirhyza-batten-storage`: portable async object storage protocols and a managed
  local POSIX provider (scoped writes, pinned reads and ranges, conditional
  replacement, bounded listing, multipart uploads).
