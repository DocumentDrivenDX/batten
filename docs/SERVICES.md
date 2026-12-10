# Batten services

What Batten provides **today (0.1.0a3)**, what is designed, and how to ask for more.
The machine-readable source of truth is [services.json](services.json), checked by
`scripts/check_services.py` in `scripts/check.py`. This page explains it. Anything
not built is also in [ROADMAP.md](../ROADMAP.md) and is not a claim of support.

## What counts as a service

An entry has a `status`:

- **shipped**: code ships and CI exercises it. It has tests, a guide or a listed gap,
  and a contract or a listed gap. Modules are in `scripts/public-api.json`.
- **designed**: a contract or design record exists, and no code ships.
- **requested**: no contract. The entry says what is needed and why.

and a `kind`:

- **capability**: an app can require it by interface ID and major version, such as
  `batten.storage.objects/1`. The ID must appear in the entry's contract.
- **module**: SDK or host machinery an app never requires.

## Capabilities

<!-- services:capabilities -->
| Capability | Interface | Status | Providers today | Contract |
|---|---|---|---|---|
| relational-data | `batten.data.relational/1` | shipped | `batten.umf_postgres` (local) | CONTRACT-001 |
| identity | `batten.identity/1` | shipped | `batten.asgi` (local), `batten.hosting.databricks.identity` (databricks) | CONTRACT-001 |
| object-storage | `batten.storage.objects/1` | shipped | `batten.storage.local` (local), `batten.databricks.volumes` (databricks) | CONTRACT-006 |
| messaging | `batten.messaging.channels/1` | shipped | `batten.messaging.sqlite` (local), `batten.postgres.messaging` (databricks) | CONTRACT-007 |
| platform-assets | `batten.platform.assets/1` | shipped | `batten.platform.local` (local), `batten.postgres.platform` (databricks), `batten.platform.databricks` (databricks) | CONTRACT-010 |
| service-binding | `batten.services.binding/1` | shipped | `batten.services.sqlite` (local), `batten.postgres.services` (local), `batten.postgres.services` (databricks) | CONTRACT-009 |
| graph-data | `batten.data.graph/1` | shipped | `batten.graph.sqlite` (local), `batten.truss.graph` (local) | CONTRACT-018 |
| ontology | `batten.ontology/1` | shipped | `batten.ontology.arras` (local) | CONTRACT-019 |
| governed-data | `batten.data.catalog/1` | shipped | `batten.governed.sqlite` (local), `batten.governed.databricks` (databricks) | CONTRACT-017 |
| scheduled-jobs | `batten.jobs.schedules/1` | shipped | `batten.jobs.sqlite` (local), `batten.jobs.databricks` (databricks) | CONTRACT-020 |
| background-runs | `batten.jobs.runs/1` | shipped | `batten.jobs.sqlite` (local), `batten.jobs.databricks` (databricks) | CONTRACT-021 |
| notifications | `batten.notify/1` | shipped | `batten.notify.smtp` (local), `batten.notify.https` (local), `batten.postgres.notify` (databricks) | CONTRACT-022 |
| realtime | `batten.realtime.channels/1` | shipped | `batten.realtime.sse` (local), `batten.postgres.realtime` (databricks) | CONTRACT-023 |
| secrets | `batten.secrets/1` | shipped | `batten.secrets.file` (local), `batten.secrets.databricks` (databricks) | CONTRACT-028 |
| network-egress | `batten.network.egress/1` | shipped | `batten.network.egress.https` (local) | CONTRACT-029 |
| ai-model | `batten.model/1` | shipped | `batten.model.https` (local), `batten.model.https` (databricks) | CONTRACT-024 |
| headless-browser | `batten.browser/1` | designed | none | CONTRACT-025 |
| permission-requests | `batten.permissions/1` | shipped | `batten.permissions.sqlite` (local), `batten.postgres.permissions` (databricks) | CONTRACT-027 |
| vector-search | `batten.search.vector/1` | shipped | `batten.vector.sqlite` (local), `batten.postgres.vector` (local), `batten.postgres.vector` (databricks) | CONTRACT-026 |
<!-- /services:capabilities -->

No capability is in `requested` status now; the section on requests below says how to add one.

**Versions.** A major version changes only for a breaking change; additive changes keep
the same major. A provider lists the majors it supports in `providers`.

**Settings.** A capability points at a JSON Schema for its requirement `settings` through
`settings_schema`. Relational data and identity take no settings in version 1. Service
binding and permission requests have no settings schema and say so in their gaps. The schema of
a designed capability describes a first design that has no working provider behind it.

**Designed is not unbuilt code.** A capability is `designed` until it has a provider. Headless
browser is the example: its client, admission rules and limits ship in the `browser` module and
are tested, but no sandbox or egress proxy ships, so nothing can render.

## Modules

<!-- services:modules -->
| Module | Import | Status | Package | What it does | Known gaps |
|---|---|---|---|---|---|
| contracts | `batten.contracts` | shipped | novirhyza-batten | Operation value types and host ports: Actor, Operation, OperationCall, OperationOutcome, Identity, Observations, Execution, HostConfig, HostServices, selected-execution ports. | none listed |
| runtime | `batten.runtime` | shipped | novirhyza-batten | Host and create_host: admission, per-operation identity checks, audit capture, bounded concurrency and timeouts, dispatch, scope draining. | none listed |
| tables | `batten.tables`, `batten.tables.execution` | shipped | novirhyza-batten | TablePort provides prepare, execute and aclose. TableExecution dispatches declared host operations through that port. | none listed |
| d1-execution | `batten.d1`, `batten.d1.writes`, `batten.d1.migrations` | shipped | novirhyza-batten-d1 | Run prepared UMF D1 commands, joins and selected connections, and apply pinned forward migrations through a deployment binding. The adapter is built and CI tests it against local sqlite3 (tests/d1); it is manual and unqualified on Cloudflare D1 until the `qualify` job runs. | Unqualified on Cloudflare: no managed Workers or Cloudflare D1 run is recorded: CI covers local sqlite3 only, and the `qualify` workflow has not run. The D1 host composition and catalog permission ledger still require release qualification. |
| asgi | `batten.asgi` | shipped | novirhyza-batten | Loopback ASGI operation transport, local identities and sessions, and the app registry. | Loopback development identities only; not production authentication |
| umf-postgres | `batten.umf_postgres`, `batten.umf_postgres.local`, `batten.umf_postgres.local.consumer`, `batten.umf_postgres.generated`, `batten.umf_postgres.generated_batch`, `batten.umf_postgres.generated_command`, `batten.umf_postgres.generated_read`, `batten.umf_postgres.generated_read_v2`, `batten.umf_postgres.generated_read_v3`, `batten.umf_postgres.generated_relationship`, `batten.umf_postgres.generated_table`, `batten.umf_postgres.local.app_worker`, `batten.umf_postgres.local.hosted_worker`, `batten.umf_postgres.local.install_plan`, `batten.umf_postgres.local.prepared`, `batten.umf_postgres.hosted`, `batten.umf_postgres.hosted_tables`, `batten.umf_postgres.local.provision`, `batten.umf_postgres.local.tables` | shipped | novirhyza-batten-local | UmfTableProvider: TablePort over UMF/Weft tables on PostgreSQL 18, including generated read, batch, command, relationship and connection routes. | Hosted PostgreSQL by DSN and Lakebase (HostedTables, tables-migrate); tested against a TLS fake on native PostgreSQL; the multi-row worker ran on Lakebase over a plain DSN (scripts/workspace_actions.py), and the HostedConnection path has not run on a workspace |
| local-host | `batten.hosting.local`, `batten.hosting.local.artifacts` | shipped | novirhyza-batten-local | LocalApplication, LocalSettings and LocalRuntime: compose host, tables, ASGI app and a local PostgreSQL cluster. Also loads layered JSON capability profiles (`load_profile`) runs application hooks, and runs declared jobs and schedules under a batch service identity. | Not an embedded or production host |
| databricks-host | `batten.hosting.databricks.identity`, `batten.hosting.databricks.prepared`, `batten.hosting.databricks.approval` | shipped | novirhyza-batten-local | The Databricks request gate resolves a forwarded person against the roster and declared grants. It can serve a prepared Batten Host, with its own verified identity service, over the shared operation transport. The installed host supplies the batch identity and request token vault. Operators can deploy the permission approval app separately and manage decisions with the permissions commands. A standalone deployment is described by a host descriptor (CONTRACT-004) whose `app-data` binding names consumer, requirement, provider, placement, ownership, resource and settings; The host admits the `app-data` data binding only with an exact provider and settings pair (`tests/local/test_databricks_relational.py`); other profile checks in `_deployment.py` are not tested individually. The Databricks providers themselves belong to their capabilities (object-storage, governed-data, scheduled-jobs, secrets, platform-assets, ai-model, the PostgreSQL stores), not to a separate `batten.databricks` module. | Only a request through the Apps proxy is trusted (the identity results of the 2026-12-09 run were observed by hand: the script asserts nothing and the call sequence is not committed), and whether another workload can reach an App's container port is not settled. Two Apps in `scripts/workspace_host.py` on the dev workspace (2026-12-09) reported the same container address and a request to it from one App reached that App's own listener, so containers appear to be in separate network namespaces; a connection to another workload's container was not found, and no address range was scanned. The check used `/probe/dial`, which the committed flow leaves off (set `BATTEN_PROBE_DIAL=1` in that App's environment to repeat it). `headers` verification still trusts the network path; The deployed host ran as an App (`scripts/workspace_host.py` on the dev workspace (2026-12-09)) on a Lakebase project with the permission ledger, the realtime relay and the send ledger, behind the approval app: it submitted its requests, refused to start while they were pending and served after approval. The Studio worker was a stand-in, so no operation was invoked in this run. The run found and fixed three defects the fakes had not shown (the host-built permission ledger and the host-built realtime broker were each refused as a second one, and the identity token limit above). The Apps runtime does not set `ENDPOINT_NAME` for a database resource, so `app.yaml` must; and an App keeps its virtual environment between deployments, so a local wheel of an unchanged version is not reinstalled; CONTRACT-004 is proposed (0.1.0): the host validates the `app-data` binding and the stores binding only; `embedded` mode is not built, only `child-process` placement is admitted, and there is no generic profile validator |
| capabilities | `batten.capabilities`, `batten.capabilities.compose` | shipped | novirhyza-batten | HostCapabilities admits declared secrets, connections, ontology, jobs and schedules against operator bindings; hooks (`with_hooks`) run around operations with a context bound to a live scope and required audit. `batten.capabilities.compose` is the host composition both hosts share: `compose` builds the capabilities and wraps execution in hooks, `LateGate` and `CapabilityBindings` carry what it needs. | Covers secrets, network egress, ontology, jobs and schedules only; Hooks cannot wrap an execution that implements the request-scoped selected protocol |
| jobs | `batten.jobs`, `batten.jobs.memory`, `batten.jobs.sqlite`, `batten.jobs.databricks` | shipped | novirhyza-batten | Declared jobs and schedules over a store and supervisor, or a platform scheduler: idempotent start by run key, cron and ISO interval recurrence in an IANA zone, catch-up policy, pause and resume, access recheck at firing, a SQLite store, and a Databricks Jobs backend. | The Databricks backend ran on the dev workspace (2026-12-09, `scripts/workspace_data_plane.py --run`): create and reset of jobs, an idempotent start (the token returns the same run), a serverless notebook-free python run with the run key and starter read back, cancel, and an unknown run answered as none. Serverless needs job-level `environments`, passed as `job_settings`. A job runs as its creator; `run_as` an app's service principal is refused (PERMISSION_DENIED) unless the creator holds `servicePrincipal.user` on it, which the app's creator does not get automatically; The Databricks job entry point (`batten-databricks job`, a wheel task) and its service-principal admission are untested against a workspace and the generated worker: no job ran as a service principal (empty service-principal email unverified); Declared hooks are banned on Databricks, so deployed apps start runs only from schedules or operators; Local runs are one admitted operation, bounded by the host's per-call timeout; A recurring local schedule needs a running host or a script that calls the supervisor's tick; no cron command exists; Owner confirmation of a schedule (confirmation_required) is not implemented; Databricks does not recheck access at firing; the job runs as its own run-as principal |
| notify | `batten.notify`, `batten.notify.memory`, `batten.notify.smtp`, `batten.notify.https` | shipped | novirhyza-batten | Declared notification channels: templated messages to identities the host can address, idempotent by key through a send ledger, held to operator ceilings (per channel, per recipient, daily, recipient allowlist), audited without the body, with SMTP and generic HTTPS JSON backends and an in-memory outbox and ledger. | The HTTPS backend is tested against a fake transport only; no vendor's request schema was checked; SMTP is tested against a local sink, not a real relay; No notification was delivered through a composed host binding on a workspace (the host admitted channels over the send ledger in an App, 2026-12-09, `scripts/workspace_host.py`) |
| graph | `batten.graph`, `batten.graph.sqlite` | shipped | novirhyza-batten | A declared property graph in Truss's model: typed nodes and edges addressed by (type, id) with declared properties, atomic groups with any/absent/version preconditions and request ids, edge pages, decoded history and a feed of whole committed transactions, over a SQLite store. | SQLite is a single-machine store; the Truss store is the `graph-truss` module |
| graph-truss | `batten.truss`, `batten.truss.graph` | shipped | novirhyza-batten-local | The graph capability on Truss in the application's PostgreSQL database: a Backend over Truss's graph interface, a provisioning step that installs Truss and accepts the catalog built from the declared graph, and the Databricks host binding. | Needs umf-truss 0.0.58 (published; it admits PostgreSQL 18 servers at or above 18.6 on the host path graph.py uses) with umf-weft 0.4.59 (the `truss` extra of novirhyza-batten-local); under 0.4.57 Truss refuses the graph interface (`execution_obligation`) and the store reports `unavailable`. Its tests skip where umf-truss is not installed, and the native CI job installs the dev group and runs them; Run on the dev workspace's Lakebase (PostgreSQL 18.7) on 2026-12-10 by `scripts/workspace_graph.py --run` (an operator-run serverless job, resources deleted afterwards; umf-truss 0.0.57 and then 0.0.58, which also passed `tests/graph` including its 10 native PostgreSQL tests locally). Under 0.0.57 `provision_graph` as the project owner failed with `ValueError: Selected psycopg/libpq/PostgreSQL tuple required` (Truss admitted server 18.6 only; Lakebase is 18.7). Under 0.0.58 the host is adopted and the install is refused: `ValueError: Truss install refused: InstallRefused third_party_grant (role_name=databricks_gateway, object_class=schema, phase=pre_ownership)`, raised by Truss before it takes ownership of the schema, leaving no `truss` schema and no Truss roles. The grant is not on `public` (its ACL lists `pg_database_owner`, PUBLIC and `databricks_superuser`) and `pg_default_acl` lists only `databricks_superuser` defaults, so where `databricks_gateway` holds it is not shown; that it is the same Lakebase grant behaviour as UMF issue 201 is a hypothesis, not observed. The script asserts that Bun runs and the owner connects and fails on the provision step; the version tuple, the refusal text, the ACLs and the unchanged schema are read from its printed output, not asserted. Not reached, so unprobed on Lakebase: Truss's roles, the catalog install, operations, the Databricks binding with a least-privilege role, and a re-run. The refusal text now names the role, object class and phase (`_refusal` in `batten.truss._provision`; before, only the code); Truss runs its catalog preparation with Bun, which must be on the host's path; a serverless job has none, the 2026-12-10 run installed the `pybun` 1.4.2 wheel from PyPI |
| realtime-broker | `batten.realtime`, `batten.realtime.sse` | shipped | novirhyza-batten | Ephemeral channel broadcast: a bounded in-memory broker with application and per-user scope, rate limits, at-most-once delivery, and a server-sent-events route for a viewer's own session. | Without a relay the broker is single-process; the PostgreSQL relay is a polled table (about two queries a second per instance with a viewer), tested on native PostgreSQL and observed once between two different Apps on one Lakebase database (2026-12-09, by hand, not asserted) |
| governed | `batten.governed`, `batten.governed.sqlite`, `batten.governed.databricks` | shipped | novirhyza-batten | Declared tables read and changed as the signed-in person: parameterized operations over declared columns, refused for service identities, with a Databricks SQL executor and a local SQLite catalog with emulated grants. | Run on the dev workspace (2026-12-09, `scripts/workspace_data_plane.py --run`) through a serverless SQL warehouse with a person's token: typed insert, select by equality and IS NULL, update and delete on a scratch table; a missing table surfaces as `unavailable`. The permission-denied mapping and a cold warehouse past the 30 s wait were not exercised |
| model | `batten.model`, `batten.model.https` | shipped | novirhyza-batten | Declared model aliases: bounded messages, an output cap, a token budget per window, schema-checked structured output, audit of token counts without text, and Anthropic and chat-completions providers over HTTPS. Aliases and budgets live here; there is no separate gateway module. | Providers not run against live services |
| vector | `batten.vector`, `batten.vector.sqlite` | shipped | novirhyza-batten | Declared vector collections: upsert, delete and top-k queries with equality filters, cosine, dot and L2 metrics, per-item reader lists that hide items from other callers, host caps, and an exact SQLite store. | No pgvector backend; brute-force store |
| messaging-core | `batten.messaging`, `batten.messaging.codecs`, `batten.messaging.sqlite` | shipped | novirhyza-batten | Declared queues and topics: idempotent publish, competing consumers with leases, ack, delayed retry, reject, lease extension, topic fan-out to declared subscriptions, bounded payloads, a UTF-8 JSON codec and a durable SQLite store. | SQLite is single-machine; the PostgreSQL store is batten.postgres.messaging |
| platform-core | `batten.platform`, `batten.platform.databricks`, `batten.platform.local`, `batten.platform.sqlite` | shipped | novirhyza-batten | Platform asset manifests and validation, read-only plans bound by hash, operator approval, idempotent apply under a ledger claim and an ownership lease with signed receipts, planned initialization phases, recovery by observation, inspection of readiness and grants, a local files provider, a SQLite ledger and a Databricks bundle provider (operator apply from a workstation CLI; the application only inspects). | The Databricks bundle provider and workspace adapter ran on the dev workspace (2026-12-09, `scripts/workspace_data_plane.py --run`) with the real `databricks bundle deploy` (the probe sets `DATABRICKS_BUNDLE_ENGINE=direct` so the CLI downloads no Terraform) and a SQLite ledger: create, the init job, a plan of none after apply, drift and `deployment_stale`, healing, and recover. `batten-databricks platform` itself and the PostgreSQL ledger have not run together: Lakebase answers only inside the workspace, so the command cannot run from a workstation |
| service-binding-core | `batten.services`, `batten.services.sqlite` | shipped | novirhyza-batten | The five service records, catalog and artifact validation, exact resolution with no fallback and inert evidence, required-cycle detection, host-issued immutable binding revisions with explicit activation, and use that rechecks the catalog, provider and grants. | No Arras discovery; No transport accessors |
| permissions-core | `batten.permissions`, `batten.permissions.sqlite`, `batten.asgi.approval` | shipped | novirhyza-batten | Permission requests derived from a manifest, an append-only hash-chained ledger of decisions and grants, routing by risk class, no self-approval, narrowing-only conditions, two approvers for credentials, envelopes, carry-forward, revocation and expiry, and a use-time check that fails closed; a minimal approval app (JSON API and one page) over operator-approved roles. | The approval app is minimal: pending requests, decide, revoke, verify; no history view, no dashboard, no per-approver rate limit, and origin plus JSON-only bodies stand in for a CSRF token |
| lintel-graphql | `batten.lintel`, `batten.lintel.asgi` | shipped | novirhyza-batten-lintel | Optional Lintel GraphQL exposure of configured operations and records; every request crosses the host's admission, permission and audit gates. | Both the PostgreSQL and D1 paths pin and are tested against `lintel-api==0.1.0a8` (the D1 path requires it); 0.1.0a6 is no longer tested.; Approval Desk GraphQL mounting is open (see ROADMAP) |
| browser | `batten.browser`, `batten.browser.conformance` | shipped | novirhyza-batten | Declared render sources and the operator's per-source approval: a required sandbox, profile pin, proxy and approver; exact public hostnames and path prefixes; limits a declaration can only lower; per-source concurrency, rate, suspension and refusal alerts; uniform refusals after a fixed floor; output type and size checks; audit without paths or content; and the adversarial conformance catalogue. | Tested against a fake sandbox here; the local provider in the chromium module has passed the conformance cases. The Databricks host's first workspace run failed before a render: Run on the dev workspace on 2026-12-10 with scripts/workspace_browser.py (operator-run, serverless job; probes/browser_entry.py), Chrome for Testing 159.0.8154.59. First run, linux64 (x86-64) build: archive size, md5 and sha256 matched (asserted by the script) but the job died with `OSError: [Errno 8] Exec format error` (hand-observed from the job log): the serverless nodes are aarch64 (Ubuntu 24.04, kernel 6.6.162.1-1.azl3, uid 1007). That exposed a Batten bug, fixed: platform_key() returned linux64 on any Linux, and pins.json had no linux-arm64 key. Second run, linux-arm64 build (archive sha256 d5ab64c278bdc6902aa45101a5b35901436e6f1334c4792a5272a1f1976f1359): the archive checked out, but the browser did not start with or without its sandbox. Verbatim: `error while loading shared libraries: libatk-1.0.so.0: cannot open shared object file: No such file or directory` (exit 127); missing: libatk-1.0.so.0, libXcomposite.so.1, libXdamage.so.1, libXfixes.so.3, libxkbcommon.so.0, libatspi.so.0. So the binding and the conformance catalogue never ran on the workspace, and the Apps container was not tried (--app was not approved). Observed, not asserted: max_user_namespaces 63511, NoNewPrivs 0, memory limit about 8.4 GB, openssl present. |
| chromium | `batten.chromium`, `batten.chromium.config`, `batten.chromium.qualify` | shipped | novirhyza-batten-local | The local host's headless browser provider: chrome-headless-shell on a DevTools pipe behind a per-job CONNECT-only proxy and request interception, a sha256-pinned binary, a scrubbed child environment, a memory and process watchdog, provider-computed binding strings, and a runner for the conformance catalogue against a loopback HTTPS fixture. | Qualified on macOS only; on Linux arm64 the pins.json key is now linux-arm64, but no build is pinned (the pin is the sha256 of the extracted `chrome-headless-shell` file, which no run has yet reported), so an operator supplies the binary and its sha256; Databricks serverless (aarch64): the Chrome for Testing arm64 build needs system libraries the node lacks. Run on the dev workspace on 2026-12-10 with scripts/workspace_browser.py (operator-run, serverless job; probes/browser_entry.py), Chrome for Testing 159.0.8154.59. First run, linux64 (x86-64) build: archive size, md5 and sha256 matched (asserted by the script) but the job died with `OSError: [Errno 8] Exec format error` (hand-observed from the job log): the serverless nodes are aarch64 (Ubuntu 24.04, kernel 6.6.162.1-1.azl3, uid 1007). That exposed a Batten bug, fixed: platform_key() returned linux64 on any Linux, and pins.json had no linux-arm64 key. Second run, linux-arm64 build (archive sha256 d5ab64c278bdc6902aa45101a5b35901436e6f1334c4792a5272a1f1976f1359): the archive checked out, but the browser did not start with or without its sandbox. Verbatim: `error while loading shared libraries: libatk-1.0.so.0: cannot open shared object file: No such file or directory` (exit 127); missing: libatk-1.0.so.0, libXcomposite.so.1, libXdamage.so.1, libXfixes.so.3, libxkbcommon.so.0, libatspi.so.0. So the binding and the conformance catalogue never ran on the workspace, and the Apps container was not tried (--app was not approved). Observed, not asserted: max_user_namespaces 63511, NoNewPrivs 0, memory limit about 8.4 GB, openssl present.; Real-browser tests are integration tests and need a Playwright-installed chrome-headless-shell |
| typescript-hooks | `batten.nodehook` | shipped | novirhyza-batten-local | Application hooks written in TypeScript: `node_hook` admits an ES module by SHA-256 and returns a `Hook` that runs it in a Node process per call (empty environment, Node's permission model on), speaking `batten.hook.node/1` on stdin and stdout. The module reaches egress, storage and jobs only through the host, which dispatches each request to the context a Python hook would be given. | Slice 1 of SD-007 only: local host, capability table version 1 with egress, storage and jobs. No models, browser, notify, realtime or assets, no `.d.ts` types package, and not admitted on the Databricks host; On Node 22 the permission model cannot deny network access; only Node 22.22.0 has been run; No guide; SD-007 and the `batten.nodehook` docstrings describe the protocol |
| postgres-services | `batten.postgres`, `batten.postgres.messaging`, `batten.postgres.notify`, `batten.postgres.permissions`, `batten.postgres.platform`, `batten.postgres.realtime`, `batten.postgres.services`, `batten.postgres.vector` | shipped | novirhyza-batten-local | batten.postgres: one connection source, schema, role pair and migration runner for PostgreSQL 18 stores, the permission ledger store with a keyed MAC on every row, the queue and topic store, the platform deployment ledger (claims, receipts, ownership lease), the vector and service-binding stores, the notification send ledger, and the realtime relay (a polled table; messages are held at most 30 s). The shipped PostgreSQL table provider is umf-postgres. | Graph store not built; Probed on the dev workspace (2026-12-08) from a serverless job: migrate as the workspace identity, a ConnectionSource over verify-full (it needs `sslrootcert` naming the operating system bundle; `sslrootcert=system` fails with psycopg's bundled libpq), a fresh credential per connection across three connection lifetimes with no prepared statements, the first call after the endpoint suspended, and the permissions ledger round trip. The project must be created with `pg_version` 18, which Lakebase accepts. The store tests ran on the dev workspace's Lakebase (2026-12-09, serverless job, PostgreSQL 18, one identity, a database per test): messaging, notify, realtime, vector, service binding, platform ledger and the concurrency suite. Across five runs the suite passed whenever every test database was ready: 59 passed on the last run. Earlier runs lost one to six connection-heavy tests each, always while setting up a database created for that test (`StoreUnavailable`, `SSL connection has been closed unexpectedly`). The cause is the first connection to a just-created database: 2 of 50 took about 15 s, the stores' default acquire timeout is 5 s, and the server itself is not the limit (`max_connections` 225, 128 simultaneous connections accepted). The fixture now connects once, with retries, before a test starts. A store that opens a pool on a new database right after creating it should allow for that wait. Not run there: the ledger integrity tests (they forge rows as a superuser) and the provisioning, privilege and migration tests (they need a separate provisioner login). The same store tests (52 across messaging, notify, realtime, vector, service binding, platform ledger and concurrency) then passed as a Databricks App's service principal (2026-12-09; `scripts/workspace_apps.py --pytest`): the App's Python 3.11 image, a login that cannot CREATE DATABASE until the Lakebase role API grants CREATEDB, and a template database a serverless job migrates for it. Relational UMF tables are still refused on Lakebase (DocumentDrivenDX/umf#201). |
| lakebase | `batten.lakebase` | shipped | novirhyza-batten-local | Lakebase endpoint approved by the pinned host document, and a cached database credential minted through the workspace SDK (batten.lakebase). | `batten.lakebase` ran from a serverless job on the dev workspace (2026-12-09, `scripts/workspace_data_plane.py --run`): a credential per connection, one mint shared by five connections, `invalidate` re-mints, `verify-full` against the operating system bundle (TLS 1.3), the response carries an expiry (about an hour), and 40 sequential mints saw no throttling. The job asserts TLS 1.2 or later, an expiry between 25 minutes and 2 hours, no throttling over 40 mints, and Lakebase's rejection of a bad token with no SQLSTATE ("OAuth: User is not authorized", "not a valid JWT encoding"), which the retry now recognises. Observed but not asserted: `sslrootcert=system` fails in a serverless job, so the bundle path is passed. Not run inside an app with its service-principal login (PGUSER equals the client id); Needs databricks-sdk (extra batten-local[lakebase]) at run time |
<!-- /services:modules -->

Modules marked `designed` in the table have a design record and no code. Two architecture names
are superseded: `batten.dev` is `batten.hosting.local`, and `batten.tables` ships as the
table port plus the UMF/Weft provider.

## Where each service is documented

<!-- services:documented -->
| Service | Status | Guide | Contract |
|---|---|---|---|
| contracts | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-001 |
| runtime | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-001 |
| tables | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-001 |
| relational-data | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-001 |
| d1-execution | shipped | `packages/batten-d1/README.md` | CONTRACT-001 |
| identity | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-001 |
| asgi | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-012 |
| object-storage | shipped | `packages/batten-storage/README.md` | CONTRACT-006 |
| umf-postgres | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-012 |
| local-host | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-012 |
| databricks-host | shipped | `docs/helix/guide/developer/hosting.md` | CONTRACT-004 |
| capabilities | shipped | `docs/helix/guide/developer/secrets-and-egress.md` | CONTRACT-028 |
| jobs | shipped | `docs/helix/guide/developer/jobs.md` | CONTRACT-021 |
| notify | shipped | `docs/helix/guide/developer/notifications.md` | CONTRACT-022 |
| graph | shipped | `docs/helix/guide/developer/graph-data.md` | CONTRACT-018 |
| graph-truss | shipped | `docs/helix/guide/developer/graph-data.md` | CONTRACT-018 |
| realtime-broker | shipped | `docs/helix/guide/developer/realtime.md` | CONTRACT-023 |
| governed | shipped | `docs/helix/guide/developer/governed-data.md` | CONTRACT-017 |
| model | shipped | `docs/helix/guide/developer/ai-model.md` | CONTRACT-024 |
| vector | shipped | `docs/helix/guide/developer/vector-search.md` | CONTRACT-026 |
| messaging-core | shipped | `docs/helix/guide/developer/messaging.md` | CONTRACT-007 |
| platform-core | shipped | `docs/helix/guide/developer/platform-assets.md` | CONTRACT-010 |
| service-binding-core | shipped | `docs/helix/guide/developer/service-binding.md` | CONTRACT-009 |
| permissions-core | shipped | `docs/helix/guide/developer/permission-requests.md` | CONTRACT-027 |
| lintel-graphql | shipped | `packages/batten-lintel/README.md` | CONTRACT-016 |
| messaging | shipped | `docs/helix/guide/developer/messaging.md` | CONTRACT-007 |
| platform-assets | shipped | `docs/helix/guide/developer/platform-assets.md` | CONTRACT-010 |
| service-binding | shipped | `docs/helix/guide/developer/service-binding.md` | CONTRACT-009 |
| graph-data | shipped | `docs/helix/guide/developer/graph-data.md` | CONTRACT-018 |
| ontology | shipped | `docs/helix/guide/developer/ontology.md` | CONTRACT-019 |
| governed-data | shipped | `docs/helix/guide/developer/governed-data.md` | CONTRACT-017 |
| scheduled-jobs | shipped | `docs/helix/guide/developer/jobs.md` | CONTRACT-020 |
| background-runs | shipped | `docs/helix/guide/developer/jobs.md` | CONTRACT-021 |
| notifications | shipped | `docs/helix/guide/developer/notifications.md` | CONTRACT-022 |
| realtime | shipped | `docs/helix/guide/developer/realtime.md` | CONTRACT-023 |
| secrets | shipped | `docs/helix/guide/developer/secrets-and-egress.md` | CONTRACT-028 |
| network-egress | shipped | `docs/helix/guide/developer/secrets-and-egress.md` | CONTRACT-029 |
| ai-model | shipped | `docs/helix/guide/developer/ai-model.md` | CONTRACT-024 |
| headless-browser | designed | `docs/helix/guide/developer/headless-browser.md` | CONTRACT-025 |
| browser | shipped | `docs/helix/guide/developer/headless-browser.md` | CONTRACT-025 |
| chromium | shipped | `docs/helix/guide/developer/headless-browser.md` | CONTRACT-025 |
| permission-requests | shipped | `docs/helix/guide/developer/permission-requests.md` | CONTRACT-027 |
| vector-search | shipped | `docs/helix/guide/developer/vector-search.md` | CONTRACT-026 |
| typescript-hooks | shipped | none | CONTRACT-003 |
| postgres-services | shipped | `docs/helix/guide/developer/postgres-services.md` | CONTRACT-007 |
| lakebase | shipped | none | none |
<!-- /services:documented -->

Not documented: no per-name API reference exists, and the check confirms that guide and
contract paths exist, not that their content is current.

## Requesting a service

A request is a pull request that adds one entry to [services.json](services.json) with
`status: "requested"`. No requested entry exists now, so the table below is the template; git history
has earlier examples.

| Field | Meaning |
|---|---|
| `id` | Short unique name |
| `kind` | `capability` if an app declares a requirement on it, otherwise `module` |
| `interface` | For a capability, the proposed `{id, version}`, for example `batten.notify` and `"1"` |
| `summary` | What it would do, in one sentence |
| `request.problem` | The need, as an app author states it |
| `request.needed_when` | The app behavior that triggers the need |
| `request.origin` | Where the request came from |
| `request.overlaps` | Optional ids of existing services it may duplicate or replace |
| `gaps` | What is missing, for example "No contract yet" |

A requested entry claims no package, imports, contract, guide, tests or providers. The
proposed interface ID has no standing until a contract declares it.

Lifecycle:

1. **requested**: the entry above.
2. **designed**: a contract declares the interface ID and version (the check fails if it
   does not), or a design record exists for a module. `request` is removed.
3. **shipped**: code, tests and a guide (or a listed gap) exist. A shipped capability
   lists at least one provider, and is either implemented by shipped modules
   (`implemented_by`) or ships its own imports.

Open: whether `request.origin` should name a person or only a source document.
