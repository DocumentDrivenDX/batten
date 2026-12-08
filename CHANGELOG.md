# Changelog

All distributions share one version and one `v*` tag. Versions before 0.1.0a3 were
separate GitHub prereleases (`runtime-v*`, `storage-v*`).

## Unreleased

- Store family on a workspace: `scripts/workspace_stores.py --job` creates a scratch schema and volume and a Lakebase Autoscaling project (PostgreSQL 18), runs `tests/stores/test_workspace.py` in a one-time serverless job (the Lakebase endpoint does not resolve from outside the private link), then deletes everything it made. It ran on the dev workspace (2026-12-08): migrate as the workspace identity, `verify-full` TLS, a credential per connection, the first call after scale to zero and the permissions ledger all passed. `verify-full` needs `sslrootcert` to name the operating system bundle. The other stores have not run there.
- Relational data on Lakebase and hosted PostgreSQL: `batten.lakebase` (`LakebaseCredentials`, `LakebaseEndpoint`, `LakebasePin`), `batten.umf_postgres.hosted` (`HostedConnection`: `verify-full`, a fresh password per connect, retries only before a session exists) and `HostedTables`, a `TablePort` over UMF on a hosted database. The host document may name three providers for `app-data` (`batten.postgres.prepared-worker`, `batten.lakebase.prepared-worker`, `batten.umf_postgres.hosted`); a failed connect is `unavailable` for a write too. New operator commands: `provision --check`, `--adopt-roles`, `--create-login-role`, `lakebase-probe` and `tables-migrate`. The runtime login now holds `batten_guard_runner` with `INHERIT FALSE, SET TRUE`. A TLS fake of Lakebase and a conformance module run the same `TablePort` cases on `LocalTables` and `HostedTables`. Not run on a workspace. Choices where the design asked: the `TablePort` provider is the Databricks provider of relational data, `verify-full` stays, the host material comes from `BATTEN_HOST_MATERIAL`, and the TLS fake listens on loopback TCP.
- Platform assets on Databricks: `batten.platform.databricks.BundleProvider` (format `batten.databricks.bundle/1`: a JSON `databricks.yml` limited to jobs, pipelines, schemas and volumes, a `.batten-digest` marker written last, drift and staleness read from live job, pipeline and Unity Catalog state, an opaque reference to the application, no delete path), `batten.postgres.platform.PostgresLedger` (shared request claims, append-only receipts, an ownership lease in database time) and `batten-databricks platform plan|apply|recover` for the operator's workstation under a deployer identity of its own; the Databricks host admits `platform_assets` when the stores binding lists `platform` and only inspects. Core changes: `Ledger.claim` (reports who inserted) replaces `record`, plus `latest`, `lease` and `release`; `Receipt` gains `operations` and `phases`, joined to the MAC only when set so old receipts still verify; a package may declare `initialize` phases (CONTRACT-010), each run once under its own `initialize` approval; the provider checks content before any effect, and `DeploymentService` takes an `audit` callback for `platform:plan|apply|recover|phase` frames. Tested on a fake workspace and native PostgreSQL; never run on a workspace.
- Permission approval on Databricks: `batten-databricks permissions list|approve|reject|revoke|orphans|prune` (the operator CLI over the PostgreSQL ledger; `--as` names the person acting and the ledger's rules apply) and `batten.asgi.approval`, a minimal approval app (JSON API and one page) whose roles come from a static table. `batten.hosting.databricks.approval` runs it as its own Databricks app with the table pinned by SHA-256, and `examples/permission-approval` is the app template. `Ledger.listing()` returns every request with its status, version and grant. A revoked required grant stops the next Databricks job run, which reads the ledger when it starts. Tested on native PostgreSQL and with fakes; never run on a workspace.
- `batten.ontology.arras_http`: `ArrasHttpBackend`, an ontology provider that calls an Arras host's operator surface over the egress `Transport` as the calling person (`parse_arras_binding`, `ArrasEndpoint`, `Credentials`, `GatewayToken`). The person's token goes in a header the operator names, beside an optional gateway bearer in `Authorization`; a call with no person token is `permission_denied` and sends nothing; declared action slugs map to Arras `module/action` in the binding; invocations need a key and are never retried; `limit` is capped at 100. The Databricks host builds it with `ontology_binding()` from operator settings, `DatabricksIdentities.credentials` and the egress transport, and the permission ledger gates `ontology:*`. Tested with a fake Arras host only: no Arras host exists for Databricks yet and nothing ran on a workspace.
- The Databricks host admits the `browser` declaration: `DatabricksBindings.browser` (`BrowserOperator`) takes the operator's `ChromiumConfig`, requires `own_hosts`, builds the binding before serving with a scrubbed child environment, and refuses a source whose sandbox string ends `+nosandbox` unless `allow_nosandbox` is set; that state is audited as `browser:sandbox-off:<source>` and refusal alerts as `browser:alert:<source>`. `scripts/probes/browser_probe.py` is the operator-run probe of whether Chromium starts under Apps constraints with and without the sandbox (written, not run). Tested with a stub browser and, nightly, a real one on the lab; never run on a workspace.
- `batten.postgres.notify`: `PostgresSendLedger`, the durable send ledger. `claim` reserves the key and takes the channel, per-recipient and daily tokens in one transaction in database time; a second instance reclaims an expired lease only for the same recipient and template; accepted keys keep their receipt for 30 days. Windows are fixed buckets (up to twice a ceiling across a boundary). `batten.postgres.realtime`: `PostgresRealtimeRelay`, a polled table relay that holds a message at most 30 seconds, skips a sender's own messages, orders by a locked head row and shares the publish ceiling across instances. The Databricks host now admits declared notification channels (the stores binding's `notify` setting builds them over the ledger, the secrets source and the egress transport) and realtime on several instances (the stores binding's `realtime` audiences build the broker and relay). Both need their component listed in the stores binding. Tested on native PostgreSQL; never run on a workspace.
- `batten.postgres.vector`: a pgvector store (exact ranking in SQL, readers applied in the same statement as the limit) and `batten.postgres.services`: a service binding store (immutable revisions, activation log). The Databricks host admits `vector_search` and `service_binding`; the stores binding lists `vector` and `services`, and service binding takes an operator catalog pinned by SHA-256 (`DatabricksBindings.services`, `load_catalog`). The shared vector and service tests and the lab run on SQLite and PostgreSQL. Not run on a workspace. Service binding: the binding ID now includes the resource, the interface is `batten.services.binding/1` with a settings schema, and a store failure is `store_unavailable` on both stores. Vector: every provider refuses non-finite numbers, NUL and lone surrogates and components beyond float32 range, and filter equality no longer treats `True` as `1`.
- `batten.postgres.messaging.PostgresMessageStore`: the queue and topic store on PostgreSQL, with leases that survive restarts and several instances (`SKIP LOCKED` claims), exact pending-byte and in-flight bounds, idempotent publish, delayed retry, sweeping and purging by `maintain`, and topology that only `provision` adds. The Databricks host admits `messaging` when the stores binding lists it and the operator passes `DatabricksBindings.messaging`. The messaging tests run on SQLite and on PostgreSQL. `Limits` gains `max_inflight_per_owner` (also enforced by the SQLite store) and `terminal_retention_ms`, which must be at least `recovery_ms`; `message_digest` is exported. Not run on a workspace.
- `batten.databricks.volumes`: an object-storage adapter over the Unity Catalog Files API 3.0, with an `http.client` transport and `volumesBinding` resolver in the Databricks host package, a fake Files API, shared storage conformance over `local` and the fake, an operator sweep for orphaned uploads, and probes P1 to P14. The signed-in person's token is the default credential. Not run against a workspace; conditional writes stay refused until the probes prove them.
- Identity: one `LocalIdentities` (`batten.asgi`) now serves the local host and the ASGI examples (the near-copy in `batten.hosting.local` is gone). On Databricks, `DatabricksIdentities` allows a person only the operations whose declared roles they hold, admits the service principal only as the batch actor, and gives a person's own forwarded token to governed data for that request only (`TokenVault`, `ForwardedCredentials`). Refusals audit as `identity:refused` with a reason class. `BATTEN_IDENTITY_VERIFICATION` (`headers` or `token`) is now required by the deployed host; `token` asks the workspace who owns the forwarded token. One conformance suite runs against both providers. Fakes only apart from this: `scripts/probes/identity_probe.py` ran once on the dev workspace: the Apps proxy sets the forwarded headers, overwrites a forged `X-Forwarded-Email`, and the forwarded token verifies against the workspace.
- The deployed Databricks host builds `HostCapabilities` and runs operator-supplied hooks, with the permission ledger as the gate. It admits hooks named by operation and declared secrets, connections, ontology, governed data, model, jobs and schedules, and refuses anything else, a ledger that is not durable and the local default-allow policy. `DatabricksIdentities` (`batten.hosting.databricks.identity`) is the Databricks identity provider. The host composition is shared with the local host as `batten.capabilities.compose`. Tested with fakes only; nothing ran against Databricks, and without a PostgreSQL ledger store a deployed host with capabilities cannot start yet.
- **Breaking:** `batten.notify.Ledger` (synchronous) is replaced by the async `SendLedger` protocol (`claim`, `commit`, `release`) and `MemorySendLedger` in `batten.notify.memory`; `NotifyBindingConfig.ledger` takes a `SendLedger`, and `Limits` moves from the ledger to each `ChannelBinding`. `claim` reserves the key and takes the rate tokens in one step, so a failed delivery releases the key and a retry sends once. A repeat key returns the first receipt, a live claim is `backpressure` (`in_flight`), and reusing a key with another recipient or template is `invalid_request` (it used to return the first receipt). A replay now renders and looks up the directory before `claim`. Delivery is at most one concurrent attempt per key and at-least-once overall.
- Fix: `NotifyBindingConfig.ledger` defaulted to one `Ledger()` instance shared by every binding, so idempotency keys and rate windows collided across applications; the default is now a new `MemorySendLedger` per binding. `create_notify` and `Notifications` take a `SendLedger`.
- Notification ceilings per channel: sends per window, a daily cap, a per-recipient window and a recipient allowlist, set by the operator in the binding.
- `batten.notify.https.HttpsBackend`: one generic HTTPS JSON backend for an email API or a chat service, over the egress `Transport`. Tested against a fake transport only. A local profile has a `notify` section (`load_profile`), and the Databricks host has an internal notification binding with a roster directory that refuses a ledger that is not durable; no durable ledger exists yet, so the Databricks host still does not admit notification channels.
- `SmtpBackend` fixes: an address with a comma, semicolon, bracket or line break is refused before any connection (it could reach several recipients), a permanent per-address refusal is `recipient_refused` instead of `unavailable`, the TLS context is injectable (`tls="implicit"` is new), and the timeout is capped at 15 seconds. Tested against a local SMTP sink.
- `batten.chromium`: a headless browser provider for the local host. `chrome-headless-shell` runs on a pipe behind a per-job proxy and DevTools request checks, with a pinned binary, a scrubbed environment and a memory watchdog; `python -m batten.chromium.qualify` runs the conformance catalogue, now thirty cases, against a loopback fixture. Qualified on macOS only; no browser build is pinned and nothing runs on Databricks.
- Object storage is wired into `HostCapabilities` on the local host and the deployed Databricks host: a `storage` setting (one requirement per resource), a `StorageBindingConfig` of providers, `context.storage(resource)`, and the permission key `storage/resource/{resource}` checked on every call and continuation. A provider whose profile does not cover the request is refused at admission. The lab declares an `attachments` resource and runs its feature tests against the local provider.
- Network egress refuses a name whose DNS answer is private, loopback, link-local, metadata or an IPv4-mapped form of one, on every host, and connects to the address it checked (`batten.network.egress.address`; a local operator can set `allow_private_hosts`). One deadline now covers the whole request and a timeout is `egress_limit`. The Databricks host has `egress_binding()`; tested with fakes only, not run on a workspace.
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
