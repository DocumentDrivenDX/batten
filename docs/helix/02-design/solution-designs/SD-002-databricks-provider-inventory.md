---
ddx:
  id: SD-002
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-011
      kind: informed_by
    - id: ADR-012
      kind: informed_by
    - id: ADR-018
      kind: informed_by
    - id: ADR-019
      kind: informed_by
---

# SD-002: What each capability needs to run on Databricks

**Status**: Inventory. Nothing here is built unless it says so, and nothing has run against a
real workspace.

The services must be implemented on Databricks. This records, from the code in this
repository, what stands between each shipped or designed capability and a deployed Databricks
app. Statements about the platform itself (what a Databricks app's filesystem keeps, which
outbound ports it allows, whether an extension exists) come from general knowledge, not from
a run here, and are marked **unverified**.

## The first gap is the host, not a capability

**Built (step 1), not run against a workspace.** `batten.hosting.databricks` used to admit a
release and serve operations without building `HostCapabilities` or running hooks; only the local
host did. It now builds them. Everything below was tested with fakes (a fake SQL API, an
in-memory ledger store marked durable, a fake Jobs API); nothing ran against Databricks, a
warehouse or a PostgreSQL database.

| Needed | What the host does now |
|---|---|
| Admit the application's hooks and declared capability settings | See "What is admitted" below |
| Build `HostCapabilities` from operator bindings, with the permission ledger as the gate | `compose_capabilities` submits the manifest's requests to the ledger, reads the grants and builds the capabilities behind them. Construction is shared with the local host: `batten.capabilities.compose` (`compose`, `LateGate`, `CapabilityBindings`), which `LocalRuntime` now uses too |
| Send capability audit into the host's own observation log | The host's `LocalObservations` is the capture passed to the capabilities, so capability audit lands in the same `audit.jsonl` as operation audit. It outlives the process only if `BATTEN_AUDIT_DIRECTORY` is on storage that does (an app's local disk may not be, **unverified**) |
| Bind each person's identity through the capability context | `DatabricksIdentities` (`batten.hosting.databricks.identity`) is the Databricks provider of `batten.identity/1`. It holds the person's forwarded access token for the one request in a `TokenVault`, and `ForwardedCredentials` gives it only to that person's own call: a service identity, a batch actor or any other person gets none, so governed data is refused. The hold lasts for the whole response, up to the token's expiry or the operator's ceiling (CONTRACT-017) |

### What is admitted, and what stays refused

Admitted:

- **Hooks, by operation name.** The application descriptor's `hooks` is a list of
  `{"operation": name}`. The release never carries hook code (SD-007's amendment for TypeScript modules is withdrawn by SD-037). The operator passes the code as
  `DatabricksBindings.hooks`, and the set must equal the declared names exactly, so a hook
  cannot be added or dropped without a new approved descriptor.
- **Declared settings** for secrets, connections (egress), ontology, governed data, the AI
  model, and jobs and schedules (the last two as before). They appear as requirements with
  their `batten.*` interface ids; the host document lists the module
  `batten.databricks.capabilities` when hooks or any of these are declared, so the approved
  environment records that this host runs capabilities.
- **Bindings are operator code**, not part of the approved descriptors: the secret scope and
  `get`, the egress transport, the Arras backend, the model aliases, the SQL executor and the
  Jobs API client. Only the jobs binding (prefix, run-as) stays in the host document. The authors
  and the ledger policy are bound by the host from the approved documents (SD-043): the authors
  are in the environment document, and the policy is batten's own default.
- A hooked operation runs inside a scope the Databricks route opens for the signed-in person.
  The local host's HTTP route now does the same (`Host.invoke_scoped`). A Databricks job runs
  the function through the same composition, so a hook cannot be skipped by starting the
  function as a job.

Refused:

- Any other declared capability (graph, vector search, messaging,
  platform assets, browser, service binding): they need a durable store or a provider this
  host does not build. A release declaring one is refused at admission.
- Python hook code taken from the release, or an operator hook set that differs from the declared one. A TypeScript module carried in the release (SD-007, withdrawn by SD-037) is refused too: a deployed host never takes hook code from a bundle.
- A host with hooks or capabilities and no operator bindings.
- **A permission ledger that is not durable.** Memory and SQLite stores are refused; a store
  must say `durable = True`. The host builds `PostgresEventStore` itself when the host document
  declares the `batten.postgres.stores` binding with `permissions` (ADR-021); its store tests (up to 25
  concurrent submissions from each of four instances, contiguous sequence, chain and MAC verified) ran on the dev workspace's Lakebase (2026-12-09), and the stock host served it there as an App (`scripts/workspace_host.py`, same day: its requests were submitted at start and decided through the approval app and the CLI).
- `LOCAL_POLICY` (default allow). A deployed host takes the normal policy, so a credential
  needs two approvers and approval decides every request.
- Governed data for anyone but a signed-in person with a forwarded token.

The stock entry point (`python -m batten.hosting.databricks`) has no place to pass operator
code, so it refuses such deployments; a deployed host that uses these is an operator program
that calls `create_app(..., bindings)`. The command line for it is not built.

## The second gap is durable state

Most shipped capabilities keep state in a SQLite file or in memory. A Databricks app's local
disk is expected to be lost when the app restarts or moves (**unverified**), and an app may run
more than one instance (**unverified**). SQLite and memory are therefore not acceptable for
the permission ledger, messages, graph data and the like.

**Built so far** (ADR-021): `batten.postgres` (connection source, migration runner), the
permission ledger store, the notification send ledger and the realtime relay. The other
components are not built, and nothing has run on a workspace. The paragraph below is the original statement of the gap.

The deployed host already requires a TLS PostgreSQL DSN for application data (`require_tls_dsn`
in `hosted_engine.py`). A single family of PostgreSQL stores, one per existing `Store` or
`Backend` protocol, would close most rows below with one connection and one set of
credentials. Two cautions from the code: ADR-018 notes that the application's own PostgreSQL
schema is UMF-managed with guard roles, so these stores need a schema and role of their own;
and the same DSN is the application's data, so the operator must approve that sharing.

## Every risky request goes through the approval ledger

The permission ledger (CONTRACT-027) is the one place an application's risky requests are
approved. A manifest only asks; nothing risky runs on a name an operator has not decided, on
any host. Today that holds for egress hosts, secret sends and uses, job run-as, model aliases,
notification and realtime channels, governed tables, messaging, vector and graph resources,
platform requirements, graph writes, ontology reads and invocations, service use and browser
sources, each checked on every call. Platform plan approval and `may_bind` are operator actions
with their own records, not application requests. It does not hold for anything a new
capability adds without a permission key. A rule for
new work: a capability with a risky request has a permission key, or it does not ship.

**Local: default allow, with a log.** Built as `batten.permissions.default_allow`. It submits
what the manifest asks for and approves all of it as the named approver `local-default`, so
the ledger records that nothing was reviewed. It is not an envelope, because envelopes cannot
approve credentials; it needs a ledger built with `LOCAL_POLICY`, where a credential takes one
`local-default` approval and nothing expires. A ledger with the normal policy refuses it, so a
production ledger cannot be switched to it. The local host profile turns it on with a `permissions` section (`bind_permissions`); the Databricks host reads no profile. Not built: a command-line flag.

**Databricks: see the requests, approve them in an app.** Not built.

| Surface | What it is |
|---|---|
| Requests table | The PostgreSQL ledger store's projection of open and decided requests, with application, key, risk class, parameters, decisions, grants and expiry. Whether a Databricks dashboard can read it directly (for example through a Unity Catalog registration of the database) is **unverified**; otherwise the approval app shows the same table |
| Dashboard | Read-only: open requests, age, decisions, grants nearing expiry, denials. A dashboard cannot approve |
| Approval app | A Databricks app that signs the approver in through the forwarded identity, maps them to roles (for example from workspace group membership, **unverified**) and calls the ledger's decide operation. The existing rules apply: no self-approval, roles by risk class, two approvers for credentials, narrowing-only conditions |

The ledger already refuses an approver without the role for the risk class; the app adds the
interface, the role mapping and notification of new requests (notifications are not built for
operators).

## Per capability

| Capability | Today | What a Databricks deployment needs | Open |
|---|---|---|---|
| Relational data | Built, not run on a workspace: `HostedTables` (served by both Databricks hosts) and the prepared application over `HostedConnection`, Lakebase credential and pinned endpoint (relational-data-databricks design) | Install `HostedTables` on a real Lakebase; the credential, `verify-full` connection and rejection handling ran from a serverless job (`scripts/workspace_data_plane.py --run`, 2026-12-09) | Whether Lakebase or an external PostgreSQL is the target |
| Identity | Forwarded-user headers resolved by `DatabricksIdentities`, with per-operation role grants; `databricks` provider recorded: the host served requests in `headers` and `token` verification on the dev workspace 2026-12-09 (the proxy sets and overwrites the forwarded headers, and the forwarded token verifies) | Run on the dev workspace 2026-12-09 (see below); recorded as a provider | Service-principal identity has an empty email; the hosted worker's acceptance is unverified; whether another workload can reach an App's container port |
| Object storage | Local filesystem, and the Volumes adapter on Files API 2.0 (`read_range` only), run on the dev workspace 2026-12-09 with `scripts/workspace_data_plane.py --run` | Conditional publish, listing and upload recovery on Files API 3.0 | Files API 3.0 is off in the workspace (`PERMISSION_DENIED`); not run inside an app |
| Network egress | Standard-library HTTPS, host-independent | Wire it in the Databricks host; operator approvals through the ledger | A restrictive workspace egress policy, unmeasured (the default policy was in force 2026-12-09) |
| Secrets | Databricks scope provider exists | Wire it in the Databricks host | Read as the App's service principal through its secret resource, 2026-12-09, and against a real scope through the SDK (`scripts/workspace_data_plane.py --run`); the host's own use of it is not wired; the SDK raises the same NotFound for a missing scope and a missing key |
| Ontology | Arras HTTP adapter, host-independent | Wire it in the Databricks host | Arras reachability from the app |
| Governed data | Databricks SQL executor, run against a serverless warehouse 2026-12-09 (`scripts/workspace_data_plane.py --run`) | Wire it; obtain each person's token | Token acquisition on Apps, unverified; the permission-denied mapping not exercised |
| Scheduled jobs, background runs | Databricks Jobs backend, run on the workspace 2026-12-09 (serverless python run, cron schedule fired, cancel; `run_as` a service principal refused without `servicePrincipal.user`); `batten-databricks job` untested; scripted in `scripts/workspace_data_plane.py --run` | Hooks on the deployed app (prerequisite); schedule-firing recheck, which Jobs cannot call today | No firing hook in Databricks Jobs |
| AI model | HTTPS provider, fake-tested | Wire it; run against a serving endpoint | Endpoint auth from an app |
| Notifications | SMTP; idempotency and rate windows in memory | Built: PostgreSQL send ledger (`batten.postgres.notify`), admitted by the host from the stores binding's `notify` setting; HTTPS backend. The store tests of the send ledger ran on Lakebase (2026-12-09, job and App); the host admitted channels over it in an App (`scripts/workspace_host.py`, 2026-12-09); no delivery through a composed host binding | Public SMTP ports 25, 465 and 587 accepted connections from an App and a probe route's direct HTTPS call completed under the default egress policy (2026-12-09); a restrictive policy unmeasured |
| Messaging | SQLite | PostgreSQL `Store` (ADR-011): leases, lapsed-lease redelivery, ack (delayed retry is not in the workspace run). Its store tests passed on Lakebase (2026-12-09, job and App), so `batten.postgres.messaging` is a Databricks provider; `transactional_publish` is refused everywhere | A deployed host serving it, unrun |
| Service binding | SQLite binding store, operator-supplied catalog | PostgreSQL `Store` (store tests passed on Lakebase 2026-12-09, job and App: a Databricks provider); catalog from the platform or Arras | Discovery through Arras, not built |
| Graph data | SQLite | PostgreSQL store, or the Truss provider once a release carries the psycopg fix | Truss has no release with the fix (latest 0.0.55) |
| Relational data | UMF tables on pgserver PostgreSQL 18 | `HostedTables` on Lakebase | Install refused on the dev workspace (2026-12-08): UMF `external-authority-present`, because PUBLIC can execute `public.grant_*` functions; UMF 0.10.21 accepts them, the roles they grant to and pgvector by name; a recorded run there remains |
| Vector search | SQLite, exact ranking | PostgreSQL store with `pgvector`, or Databricks Vector Search | Lakebase PostgreSQL 18 offers `vector` and `lakebase_vector`; the `vector` provider's store tests passed there (2026-12-09, job and App: a Databricks provider); the deployed host is unrun |
| Realtime | In-memory broker, one process | Built: a PostgreSQL polled relay (`batten.postgres.realtime`) for several instances, admitted from the stores binding's `realtime` audiences; `LISTEN`/`NOTIFY` deferred. The relay's store tests passed on Lakebase (2026-12-09); two different Apps shared one relay in a hand-compared watch (`scripts/workspace_host.py`, 2026-12-09), not replicas of one App | The Apps proxy flushes each event and closes a connection after about 300 s; the viewer reconnects and a message sent meanwhile is lost |
| Permission requests | SQLite hash-chained ledger | PostgreSQL event store with the same hash-chain checks; this is the most urgent store, since approvals and audit must survive a restart. The store passed the concurrency test on Lakebase (2026-12-09; an empty-ledger read under the workspace key ran in the job only); the ledger integrity tests need a superuser and do not run there | The approval app and `batten-databricks permissions` ran on Lakebase as the host's ledger 2026-12-09 (`scripts/workspace_host.py`); the app cannot refresh a Lakebase credential; approver notification not built |
| Platform assets | Local files provider | `batten.databricks.platform` bundle provider (ADR-012): read-only plan, approval, apply, receipts. The PostgreSQL deployment ledger's store tests passed on Lakebase (2026-12-09); the bundle provider ran on the dev workspace 2026-12-09 with a SQLite ledger (`scripts/workspace_data_plane.py --run`); the PostgreSQL ledger from `batten-databricks platform` has not run there | Bundle APIs the app's principal may call |
| Headless browser | Client and provider built; host builds it from an operator binding, not run on a workspace | Child-process provider with request limiting (ADR-019) | How the browser binary reaches an app, unverified |

## Run on the dev workspace (2026-12-09)

`scripts/workspace_host.py` creates a Lakebase PostgreSQL 18 project, a secret scope and three
Apps named `batten-test-host-<id>`, runs the stock host entry point (`python -m
batten.hosting.databricks`) in two of them with the Studio worker replaced by a stand-in, and the
approval app in the third. The `down` command deletes everything (`up` also deletes on failure
or interrupt). Results:

- **Start.** The pinned cohort and release were admitted from wheels installed by the Apps
  build; the store family opened on Lakebase with the service principal's own credential. The
  runtime did not set `ENDPOINT_NAME`, so `app.yaml` does. The host refused to serve while its
  permission requests were pending (the deployment fails as "App crashed at startup").
- **Identity.** Served in `headers` and `token` verification; roles resolved; the proxy overwrote
  a forged email; the script always sends a bearer, so the proxy's handling of a request without one was not
  exercised. The forwarded
  token is 1,264 bytes, which the gate's 256-byte limit had refused.
- **Container reachability.** Not settled. Both Apps report the same container address and a
  request to it reaches the App's own listener. No address range was scanned.
- **Permissions.** Submitted by the host at start, listed and decided through the approval app
  and the CLI, revoked through both, and `verify` true. The CLI ran from a serverless job because
  the Lakebase endpoint does not resolve outside the workspace.
- **Realtime.** A message published through one App was seen on a different App (not a replica)
  in a hand-compared watch; `relayed: true` only means the relay row was written. The proxy flushes events, tolerates 120 s
  of silence and ends every connection at about 300 s.
- **Egress, notifications, secrets.** A probe route's direct `HttpsTransport()` call (the
  deployment declares no egress, so no provider is recorded) and public SMTP ports work from an
  App under the default policy; the port 5432 dial failed (most likely no IPv6 route) and shows nothing about policy; the send ledger ran on Lakebase; a scope secret was read as the
  App's principal.

Not run: an operation through the Studio worker, a Lakebase credential that refreshes in the approval app (the stock app takes a static DSN), a notification delivered by a composed host
binding, a restrictive egress policy, and a credential request that needs two approvers.

How these were established: `call` and `watch` print responses and the probe routes print
results; nothing in the script asserts. Every result above (identity admission and refusal, the
forged email overwritten, member read allowed and write refused, the health check refused as
`absent`, approval, revoke then `permission_denied`, `verify` true, the stream timings, a POST
without `Origin` refused) was read by hand on 2026-12-09, and the exact call sequence is not
committed. Container reachability used `/probe/dial`, which the committed flow leaves off; to
repeat it set `BATTEN_PROBE_DIAL=1` in that App's environment.

## Suggested order

1. **Host.** Ran as an App on the dev workspace 2026-12-09 (see above). Remaining: a way to pass operator
   bindings without writing a program (the stock entry point started on the stores binding's
   PostgreSQL ledger).
2. **Durable stores and approval.** The PostgreSQL store family, starting with the permission
   ledger, then the requests table (the approval app ran 2026-12-09), then messaging, service binding, notification idempotency and graph.
3. **Wire what already exists.** Secrets, egress, governed data, model, identity and jobs, then
   qualify each against a real workspace.
4. **Providers that need new platform code.** Volumes object storage, the bundle provider,
   vector search and realtime.
5. **Headless browser.** After the host can run it and its dependencies (ADR-019).

## Verification

A capability is not shipped on Databricks until a run against a real workspace passes. The
inventory (`docs/services.json`) records Databricks as a provider host after an operator-run,
documented, scripted workspace run, dated in the entry, with the script named (for the
PostgreSQL stores: `scripts/workspace_stores.py --job` and `scripts/workspace_apps.py --pytest`).
Each entry states the date of its last run. A CI or nightly job that reruns them is a
later hardening, not built. The `governed-data`, `scheduled-jobs`, `background-runs` and `secrets` Databricks providers, object storage and the bundle provider ran under `scripts/workspace_data_plane.py --run` (2026-12-09); the `ai-model` Databricks provider predates this rule and is fake-tested only.

## PostgreSQL stores on Lakebase (2026-12-09)

The seven store test files (messaging, notify, realtime, vector, service binding, platform ledger, concurrency) ran twice against a Lakebase Autoscaling project: in a serverless job as the workspace identity (`scripts/workspace_stores.py --job`) and inside a Databricks App as its service principal (`scripts/workspace_apps.py --pytest`, 52 passed). An App's principal connects with a minted credential and cannot `CREATE DATABASE` (whether it may create the `vector` extension in a database that lacks it was not probed; the template's extension is created by the job), so the test database template is migrated by a job and CREATEDB is granted through the Lakebase role API (`ALTER ROLE` is refused: the workspace identity does not own the principal's role). Not run there: the ledger integrity tests (superuser) and the provisioning, privilege and migration tests (a separate provisioner login). Relational UMF tables are refused on Lakebase (UMF issue 201).
