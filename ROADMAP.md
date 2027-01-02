# Roadmap

What Batten does today is in the [README](README.md). This file lists what is
designed but not built. Nothing here is a claim about the current release.

## Not built yet

- **Python-only backend with a locked module set.** [SD-037](docs/helix/02-design/solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md) is the owner's decision: a host is one Python process, no Node process runs on any host, modules come only from a locked design-time set, and hooks are Python that the operator installs. Its addendum settles two more: hooks stay in the host's process and reach the platform only through the call's scoped context, and no secondary runtime or application server process runs beside a host on any host — SD-023's companion server (#168) is withdrawn. Headless Chromium and `mini-racer` are barred from hosts, and pinned executables are not planned for them. The lock is built ([ADR-023](docs/helix/02-design/adr/ADR-023-host-module-locks.md)): one per host profile with hashes, the install file generated from it, the Databricks host's start check over every installed distribution, and the CI check. Operator commands check a lock of their own ([ADR-025](docs/helix/02-design/adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)); it has not run on a workspace. Not built: the import allow-list for hooks, a host that interprets a studio document without the prepared worker, a Truss release without `mini-racer`, generated hooks as proposals under the permission ledger, and removal of the transitional Node code (the prepared worker and its four profiles, `batten.nodehook`, bundled `.mjs` hooks). Until that removal the Node 25 gate stays, and the deployed studio stays on the Batten commit it vendors from before the gate.
- **Prepared Lintel API and a TypeScript Relay client.** With the `lintel` extra
  installed, the approval desk serves `list`, `get`, `submit`, `edit` and `decide`
  at `/apps/approval-desk/api/graphql` through `LintelExecution` (CONTRACT-016). Host
  composition builds that route; generic core and ASGI code do not import Lintel
  or GraphQL, and resolvers do not call a table provider. Not built: a
  `lintel.prepared-api/5` document (prepare v1 rejects this UMF; v5 needs a
  generated read algebra this table deployment does not bind), Relay global IDs
  from that document, typed changes, and Relay's store. The read-only page is slice 1 of
  [SD-009](docs/helix/02-design/solution-designs/SD-009-browser-graphql-client.md), which
  says what slices 2 and 3 add.
- **Arras against a running service.** Two ontology adapters ship: `batten.ontology.arras`
  (in-process) and `batten.ontology.arras_http` (an Arras host's operator surface, for the
  Databricks host). Both are tested against stand-ins or a fake Arras host, not a running Arras.
  Not built: the Arras host on Databricks itself (Arras ships no production server; Batten owns
  a reference host, decided in SD-008, whose version policy and shape are still open there,
  the interface it must meet in the ontology guide), a run against real Arras, and
  a workspace run of the forwarded person token reaching it. Arras has no adapter over Batten's
  tables, so relational and ontology data stay separate stores.
- **Truss graph storage.** The Truss store (`batten.truss.graph`) and the Databricks host binding are built against Truss's graph interface (DocumentDrivenDX/truss#69). The `truss` extra of `novirhyza-batten-local` declares `umf-truss==0.0.58` with `umf-weft==0.4.59` (0.4.57 is refused by Truss); the dev group pins the pair and the native CI job runs the Truss graph tests. On Lakebase (PostgreSQL 18.7) Truss's install is refused with `third_party_grant` for the platform roles Lakebase's event triggers grant to; `provision_graph(tolerate_lakebase_platform_grantees=True)` (off by default; accepts exactly the four platform roles; trade-off in the graph guide) installs it, and `scripts/workspace_graph.py` (2026-12-10) ran provisioning, graph operations and the Databricks binding as a non-owner role there. Not built or shown: a deployed host serving a graph, an App service principal as the runtime role, an idempotent re-provision (a second call is refused with `already_installed`). `umf-truss` depends on `mini-racer`, which SD-037 bars from hosts; Truss must drop it.
- **Tether agent execution, remaining work.** `batten.tether` (wheel `novirhyza-batten-tether`,
  Tether 0.4.2) ships SD-010 slices 1 to 3 and the API half of slice 4: agent model calls through
  a declared alias, declared operations as Tether tools, agent sessions with workflow states,
  policy composition, Tether's PostgreSQL store with restart recovery on both hosts, and Tether's web API
  mounted behind the local host's gate, the desk's assistant page, and the evaluation runner over
  replayed fabricated cassettes (slices 4 and 5). The desk assistant runs only against Tether's
  scripted and replayed models and a fabricated desk model. The
  Databricks host serves the same API, tested on local PostgreSQL with a fabricated endpoint. Not
  built or shown: a live model run, an agent in an App, text streamed from another instance,
  scoped retrieval, and citations in replies or an evaluation check for them. An application can
  start a session about named resources, which are checked at every gate, where a running turn may
  reuse an allowed answer for less than one second (CONTRACT-033, CONTRACT-035); the standalone
  Databricks host cannot start one.
- **Agents in a bundled app.** A bundled app cannot declare a model alias or an agent. [SD-019](docs/helix/02-design/solution-designs/SD-019-agents-in-a-bundled-app.md) proposes both on the existing Tether binding, and leaves files a person attaches to a later design. Not built.
- **Faster agent turns, remaining work.** On a remote database a turn spends seconds on its permission gates,
  each of which Tether commits to its journal.
  [SD-030](docs/helix/02-design/solution-designs/SD-030-permission-gate-cost.md) measures where the time
  goes. Its two changes in Batten and its three requests to Tether
  ([#113](https://github.com/DocumentDrivenDX/tether/issues/113), [#114](https://github.com/DocumentDrivenDX/tether/issues/114),
  [#115](https://github.com/DocumentDrivenDX/tether/issues/115), in Tether 0.4.1) are built. None has been
  measured on a workspace.
- **Arras discovery and validation module.** A proposed `batten.arras`: ontology validation plus the graph discovery that CONTRACT-009, CONTRACT-004 and ADR-013 expect a host to select. The ontology adapters ship (above); this module does not, and service-binding discovery through Arras is not built. Depends on Arras and the service catalog.
- **MCP served by the hosts.** `batten.mcp` (CONTRACT-039, wheel `novirhyza-batten-mcp`) ships as library code on the official MCP SDK, revision 2026-07-28: a tool catalog, stdio and stateless streamable HTTP. The local host serves a bundle's operations over stdio (`batten run BUNDLE --mcp-catalog FILE`, `mcp` extra, in no host lock). The `databricks-apps-mcp` host profile can install the SDK on an App (ADR-027). Not built: a `/mcp` route on the Databricks host, agents naming catalog entries, earlier MCP revisions, and MCP resources, prompts and server-sent events.
- **UMF validation.** A proposed `batten.umf`: native validation of application, module and UI UMF documents and projection of their metadata (CONTRACT-003). Service binding and platform assets check digests only.
- **Packaging.** A proposed `batten.packaging`: wheel metadata, artifact verification, digest and dependency checks. Depends on the contracts; `.bab` bundle admission and the service-binding digest checks are the artifact checks that ship.
- **Testing helpers.** `batten.testing` (`novirhiza-batten-testing`) is built with every release and attached to the GitHub release, not published to the package index yet, and carries the Databricks host's test support (SD-043). Not built: portable doubles, outcome recorders and public-port conformance runners; the workspace fake answers only the person's read and the service principal's sign-in.
- **Worker transport.** A proposed `batten.workers`: worker transport, signed authority envelope, process supervision and limits. Depends on the runtime and contracts; hooks run in-process or, on the local host until it is removed (SD-037), as a Node child (`batten.nodehook`). A worker under SD-037 is not a Node process or another interpreter. No out-of-process application code runs until a decision record accepts a design in this slot: the SD-037 addendum withdraws the companion server of SD-023 (#168), and `batten.workers` itself remains a proposal.
- **Browser client.** A proposed client for frame calls, navigation, focus, views and downloads (AppHost in architecture.md; client slice in CONTRACT-012). The approval desk's TypeScript is an authored app, and `tests/apps/host.ts` is a test harness, not this client.
- **Generic host profiles.** CONTRACT-004 is proposed. The Databricks host validates its `app-data` and stores bindings, in `standalone` and `embedded` mode. A general profile validator is not built, and only `child-process` placement is admitted.
- **One host serving many draft apps.** `batten run` serves one bundle, and the registry's app list is fixed at start. [SD-013](docs/helix/02-design/solution-designs/SD-013-one-host-many-apps.md) proposes a host for drafts on sample data that admits, replaces and removes apps while it runs, and a narrow identity that lets an application's server admit drafts only. Not built.
- **ux-builder binding** for design artifacts. UI today is the authored
  TypeScript app in `examples/approval-desk`.
- **Jobs and schedules, remaining work.** `batten.jobs` ships (local SQLite and
  supervisor, Databricks Jobs backend; ADR-018). The Databricks backend ran on the dev workspace (serverless python run, a `*/5` schedule, cancel). The Databricks job entry point
  ran there as a service principal with a stand-in worker (2026-12-15). Not built: a cron-driven tick and owner confirmation of a
  schedule. A run can ask whether a person is still admitted (`context.person`); not built: seeing that
  the workspace deactivated them, and reading the roles their groups grant.
- **Notifications, remaining work.** `batten.notify` ships SMTP and generic HTTPS JSON backends, an in-memory send ledger and a PostgreSQL send ledger that the deployed Databricks host builds from the stores binding (its store tests ran on Lakebase, 2026-12-09; the host admitted channels over it in an App, 2026-12-09, where the ledger's claim, commit, replay and content-mismatch ran). Not built: groups, delivery tracking, vendor adapters, the PostgreSQL ledger on the local host, and any notification delivered through a composed host binding or run against a real relay or provider.
- **An in-app inbox.** [SD-020](docs/helix/02-design/solution-designs/SD-020-in-app-inbox.md) recommends that an application keep its inbox in a table it declares, and weighs that against an inbox the host keeps. Proposed; nothing is built in Batten for either.
- **Graph data, remaining work.** `batten.graph` ships with a SQLite store. Not built: non-scalar property types, and a shared transaction with relational data.
- **File and stream transport, remaining work (CONTRACT-012).** The local host and the standalone and embedded Databricks hosts serve single-use upload and download tokens, and an operation may declare its own time limit. On Databricks the tokens are in the stores schema, so any instance honours one once (tested on local PostgreSQL 18; not run on a workspace). Volumes cannot enforce create-only, so an upload there needs an object the host names (`upload_assigned`): that nothing is replaced then rests on the host-assigned key, in a namespace closed to every other key, and not on the store. It is tested with a fake Volumes transport only. Not built: resumable or ranged transfers, and streamed outcomes (specified only).
- **Release migrations with data steps.** Re-admitting a bundled store takes only added nullable or defaulted fields. [SD-014](docs/helix/02-design/solution-designs/SD-014-release-migrations-with-data-steps.md) proposes an approved plan for a stopped local host that keeps every row (new tables, retired fields, checks counted against existing rows), and a release's data steps run once by its worker in the same transaction. The Databricks host is left to a later design. Not built.
- **Realtime, remaining work.** `batten.realtime` ships a broker with operator audiences, a ledger-checked server-sent-events route (local host and the deployed Databricks host), the `Relay` seam and a PostgreSQL relay that the Databricks host builds from the stores binding for several instances (its store tests ran on Lakebase, 2026-12-09; the host route and the relay ran in two different Apps on one Lakebase database the same day, observed by hand). Not built: a scripted check of cross-instance delivery or a run with replicas of one App, a dropped-message signal to viewers, browser client subscription, and UMF payload types.
- **Governed data, remaining work.** `batten.governed` ships a Databricks SQL executor and a local SQLite catalog. The SQL executor ran against a serverless warehouse on the dev workspace with a person's token. Choosing among operator-offered warehouses (PRD FR-10) ships when the stores binding lists `settings` and more than one warehouse is offered: the choice is a `person_settings` row and is not a grant. One configured `warehouse_id` is unchanged even when `settings` is listed, and a deployment that does not list `settings` keeps that warehouse and refuses a choice. Named statements (joins and aggregates by declared id) and a grants report ship, run on the local catalog only. Not built: token acquisition and refresh for each person, per-person database roles (designed in CONTRACT-017), Unity Catalog grant reporting, and lineage; the permission-denied mapping has not been exercised.
- **AI model, remaining work.** `batten.model` ships aliases, budgets and two HTTPS providers. Not built: a run against a live service, embeddings, durable spend outside the Databricks host, streaming, tool use and the `mcp` path for model-started writes.
- **Vector search, remaining work.** `batten.vector` ships a SQLite store and a pgvector store (`batten.postgres.vector`, opt-in locally and built by the Databricks host; its store tests ran on Lakebase, 2026-12-09, in a job and as an App's service principal; the deployed host serving it has not run), both with exact ranking. Keyword search and an extractor port with a plain-text extractor ship. Not built: an approximate index (specified in CONTRACT-026), deriving `readers` from a source record's grants, hybrid ranking, and extractors for other formats.
- **Messaging, remaining work.** `batten.messaging` ships queues, topics and a SQLite store. `batten.postgres.messaging` is the PostgreSQL store the Databricks host builds (its store tests ran on Lakebase, 2026-12-09, in a job and as an App's service principal, covering leases, lapsed-lease redelivery and ack but not delayed retry; the hosted worker's use of it ran on a workspace, below). The local prepared-app host (profile `umf.app.local-postgres/2`) applies several row changes, selector effects (including stepping with a cursor) and staged messages in one transaction (SD-006). The hosted worker (`umf.app.hosted-postgres/2`) stages into the stores-schema outbox that `PostgresMessageStore` consumers read, written and tested on native PostgreSQL. The worker was run on a PostgreSQL 18 Lakebase Autoscaling project on the dev workspace (stores migration, outbox link, multi-row apply with a message, lookup, rejection, step, stage gate, concurrent writers), and as a Databricks App on `ashlar-dev` (Studio PR #8's hosted `/2` worker): invoke, replay, lookup, `not_found`, a recorded rejection and its replay, a staged message, and a stage grant revoked (`permission_revoked`, nothing written). The job `--issued-at` format was not exercised (no job was run), and the App run did not step (Studio emits no stepping; the Lakebase run did). The Databricks host asks the permission ledger for `messaging/stage/<resource>` before an action stages (the local host has no ledger and trusts the prepared declaration). `batten.umf_postgres.local.consumer.OutboxConsumer` reads the local outbox (at least once; a handler is code the operator supplies, there is no CLI). Receipts are pruned only by the operator command `batten-databricks receipts-prune` (schema owner login); nothing schedules it. Not built: operator redrive, topology reconciliation, scheduling across tenants, a host-owned consumer loop, profile digest pinning, and UMF-qualified payload profiles.
- **Undoing an action's run.** An action's receipt says what it returned, not which rows it changed. [SD-025](docs/helix/02-design/solution-designs/SD-025-undoing-an-actions-run.md) proposes an `undo` operation that puts back the rows of a person's own recent run, refused `undo_stale` when a row has changed since. It depends on the row capture proposed in SD-029 ([#172](https://github.com/DocumentDrivenDX/batten/pull/172)). Not built.
- **Platform assets, remaining work.** `batten.platform` ships manifests, plans, approval, apply, receipts, recovery and inspection with a local files provider and a Databricks bundle provider (operator CLI, PostgreSQL ledger, minimal initialization phases; the ledger's store tests ran on Lakebase, 2026-12-09; the bundle provider and workspace adapter ran on the dev workspace with a SQLite ledger, but the operator command with the PostgreSQL ledger has not, because Lakebase is private-linked). Not built: destroy and ownership transfer, migration phases, reading approvals from the permission ledger, and externally attested receipts.
- **Service binding, remaining work.** `batten.services` ships records, resolution, evidence, binding revisions and checked use over an operator-supplied catalog. Not built: discovery through Arras, transport accessors for graph, table, api and messaging bindings, retirement with dependents and drain, and UMF validation of contracts and descriptors.
- **Operator approval of what an application only declares.** Egress now refuses every host until the operator approves it and pairs each secret with its hosts. Notification recipients and volume now have operator ceilings. The persistent permission ledger is built (CONTRACT-027). Secret values reach a source only by the operator's hand: [SD-017](docs/helix/02-design/solution-designs/SD-017-setting-a-secret-value.md) proposes host routes through which a present person with a role the app names sets or clears a declared secret's value, never returned. Not built.
- **Permission requests, remaining work.** `batten.permissions` ships the ledger, extraction, admission and a use-time check for every capability that carries a permission key. The PostgreSQL store's concurrent-submission test ran on Lakebase (2026-12-09; an empty-ledger read under the workspace key ran in the job only); its ledger integrity tests need a superuser and did not. The operator CLI (`batten-databricks permissions`) and a minimal approval app with a static role table ran against the host's Lakebase ledger as Apps on the dev workspace (2026-12-09; `orphans`, `prune` and a credential that needs two approvers were not run, and the approval app held one one-hour Lakebase credential because the stock app takes a static DSN). Not built: approver notifications, workspace-group roles, a history view and the grant ID in audit frames. Platform plan approval and service `may_bind` are operator actions with their own records.
- **A person's own account at another service.** Egress signs in with the application's secret or the person's platform token, and there is no sign-in flow to another service for each person. [SD-021](docs/helix/02-design/solution-designs/SD-021-a-persons-own-account-for-egress.md) proposes host routes through which a person connects their own account (OAuth 2 authorization code with PKCE), tokens the host keeps and refreshes per person, and connections that send that person's token. It lands after SD-017, which is also proposed. Not built.
- **Databricks providers for every capability** ([inventory](docs/helix/02-design/solution-designs/SD-002-databricks-provider-inventory.md)). The deployed Databricks host now builds capabilities and runs operator-supplied hooks behind the permission ledger (tested with fakes, and run as an App on the dev workspace on 2026-12-09 with a stand-in for the Studio worker), and the stock command line can start a release whose only operator input is the PostgreSQL ledger (the `batten.postgres.stores` binding, tested on a local PostgreSQL and run on Lakebase by the stock entry point in that App); most other state is SQLite or in memory. The services must run on Databricks. Every risky request must go through the approval ledger: local default-allow with a log, and on Databricks an operator CLI and a minimal approval app (run on the dev workspace against Lakebase, 2026-12-09, with one static one-hour credential; no requests table or dashboard). Today governed data, scheduled jobs, background runs, secrets, the AI model, object storage (Files API 2.0, read_range only) and the platform bundle provider have a Databricks provider, and so do the PostgreSQL stores (messaging, vector search, service binding, notifications, realtime, permission requests and the platform ledger) for the store: their store tests ran on Lakebase (2026-12-09); the deployed host served realtime, permission requests and the send ledger from an App that day (`scripts/workspace_host.py`) and the others are unserved. Relational data on Lakebase is built (`batten.lakebase`, `HostedConnection`, `HostedTables`, `tables-migrate`); the credential and connection code ran from a serverless job on the dev workspace, while `HostedTables`, which both Databricks hosts serve on local PostgreSQL, has no recorded install there: UMF 0.10.21 accepts Lakebase's own functions, the roles they grant to and pgvector by name, tested on local PostgreSQL. Not built for it: jobs, which need the host to write as the batch role. Graph data on Truss is built (`batten.truss.graph`, `graph_binding`) and ran on Lakebase on 2026-12-10 with `tolerate_lakebase_platform_grantees` set. Without one: ontology, network egress and the headless browser.
- **Re-admitting a release on the Databricks host.** A prepared worker's database is pinned to the whole release digest, so any change to its actions or rules needs a fresh database. [SD-024](docs/helix/02-design/solution-designs/SD-024-re-admitting-a-release-on-the-databricks-host.md) is the hosted counterpart of the local host's `--readmit`, accepted: an operator command, `batten-databricks readmit`. Slice 1, in #256, re-admits when the install plan is unchanged, refuses `tables_changed` otherwise, and withdraws rights the new release no longer needs as a separate step. Slice 2 also takes the fields the local host lets a release add, checked against the live tables. Slice 2 is not built, and support on Lakebase is not claimed before a workspace run (slice 3).
- **Headless browser, remaining work.** SD-037 bars headless Chromium from hosts, so the host-side items below are not planned; how an application gets a rendered page without a browser on the host is not decided. `batten.browser` ships the client, admission rules, limits, throttle, uniform refusals, output checks and the conformance catalogue. The local host has a provider (`batten.chromium`) and the Databricks host builds it from an operator binding. Not built: a host serving a render in a Databricks App (the provider's binding and conformance catalogue passed in an App on 2026-12-10, but no host process rendered there), a way to supply the browser and its libraries without a start-up download from the archive, reaping of killed browser processes in a container whose PID 1 does not, pins for linux-arm64 and macOS, scripted interaction, login flows, application-supplied HTML, and attestation of a third-party rendering service.
- **Declarative coverage.** An application should declare records, CRUD, forms, workflows, a chat assistant and a graph with no code; capabilities are reachable today only from procedural hooks. See [SD-003](docs/helix/02-design/solution-designs/SD-003-declarative-coverage.md) and the proposed effects contract (CONTRACT-030). Workflows should use UMF's workflow declarations with Batten as the consumer (ADR-020); the repository pins UMF 0.10.21, `umf.workflow` imports from Python, and umf#190 is closed, so the consumer can be built; conversations and graph projection are not designed. The reference application, a case tracker, is scoped in [SD-004](docs/helix/02-design/solution-designs/SD-004-reference-application.md).
- **Pinned executables, not planned for hosts.** SD-037 rules that no host builds a binding, so the host items below are not planned. `batten.executables` ships the client and its rules and `batten.pinned` the local runner ([CONTRACT-040](docs/helix/02-design/contracts/CONTRACT-040-pinned-executables.md)). Before any host builds a binding, Linux runs must confine the host user's files and path-named Unix sockets (today a program can read and write the first and reach the second); until then a host that builds one is not to be approved for Linux. Not built: a host that builds a binding (both refuse an application that declares a tool), a Databricks runner, network grants, macOS isolation shown in CI (there is no macOS runner), confining file access and path-named Unix sockets on Linux, ending a detached process on macOS, and memory, CPU and disk ceilings.
- **Host module locks, remaining work** ([ADR-023](docs/helix/02-design/adr/ADR-023-host-module-locks.md), [ADR-024](docs/helix/02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md)). The Databricks host refuses to start unless the installed distributions are exactly its lock, which includes `novirhyza-batten-tether` and Tether, plus at most one application wheel that the deployment declares with its hash. The deployment declares the App's generated `requirements.txt` by its hash, and the host refuses to start without it; that holds only for an App built from that file, because the Apps build runs whatever file it is given. Not built: the control outside the App that the deployed source is the prepared one (only the operator's identity holding `CAN_MANAGE` on the App, and a deploy step that compares the uploaded workspace source with the prepared folder before `apps deploy`), the check on the local host, the hook import gate that reads the lock's `hooks` marks, a lock for Linux arm64 or Intel macOS, and a host profile with gRPC export or presence. The Apps profile is Python 3.11 only.
- **TypeScript hooks, withdrawn.** [SD-007](docs/helix/02-design/solution-designs/SD-007-typescript-hooks.md) is withdrawn whole by SD-037. Its slice 1 (`batten.nodehook.node_hook`, a digest-admitted ES module in a Node process per call, on the local host) still ships as transitional code and is to be removed. Models, browser, notify, realtime and assets in its capability table, the `.d.ts` package and admission on the Databricks host will not be built.
- **Object storage on Databricks, remaining work.** The Unity Catalog Volumes adapter and its Files API transport ran on the dev workspace on Files API 2.0 with a person's token (read_range only; Files API 3.0 is switched off there), and Databricks is recorded as a provider; it has not run inside an app. Conditional writes (`create_only`, `conditional_replace`, `conditional_delete`) are refused until probes P1 and P2 show the service enforces them at commit; atomic publication, resumable uploads and sealed cursors are not built; the host does not yet construct the provider from an operator document at startup. Other remote object stores do not exist.
- **Production identity.** The local host uses loopback development identities;
  the Databricks Apps host admits the users an environment lists, and in `token` mode the
  members of a workspace group it marks with `admit`, and allows each the operations their
  declared roles permit. Groups are read with the person's own token and can also grant
  declared roles (`groupRoles` in the environment).
  [SD-022](docs/helix/02-design/solution-designs/SD-022-a-persons-groups-on-the-databricks-host.md)
  designs admission by group (R11). Slice 2 is built: admission, the login pin and `not_known` for
  a job, and so are slices 3 and 4: an agent's turn, a session stream and a realtime channel ask
  again, so they end when the person leaves the group. It has not run on a workspace.
  With UMF tables a group admits only the people the operator has added
  (`tables-migrate --add-person`, SD-033). The person's groups reach a prepared worker
  with `groupNames` (slice 1). Not built: group claims on the local host and a general identity
  provider.
- **Person-only operations and passkeys, remaining work.** `batten.presence` (extra `presence`)
  ships `Operation.person_only`, the gate's passkey check, enrollment after a step-up, an
  in-memory credential store and browser routes an application mounts on its own ASGI app, tested
  with software authenticators ([SD-036](docs/helix/02-design/solution-designs/SD-036-person-only-operations-and-passkeys.md),
  CONTRACT-037). No shipped host wires it: neither the local bundle host nor the Databricks host
  reads `person_only` from a declaration or mounts the routes. Not built: a PostgreSQL credential store shared by every instance, an IdP step-up
  (the local step-up is a stand-in), presence on the Databricks host, a browser page that asks for a
  passkey, and a run with a real authenticator. A browser refuses WebAuthn on an IP-address origin,
  so the local host's `127.0.0.1` origin cannot use a real passkey.
- **People added after a table install, remaining work.** The operator adds one named person to an
  installed UMF table set with `tables-migrate --add-person` (SD-033), and the host learns of them when
  it starts again. It ran on local PostgreSQL 18 with Lakebase imitated, not on a workspace. Not built:
  a host that learns of an added person without a restart, removing a person or changing their database
  groups, and adding people on the local development host, whose people are fixed at `init`. Spare roles
  ([SD-031](docs/helix/02-design/solution-designs/SD-031-people-added-after-a-table-install.md)) are
  rejected. One shared database role with a signed person, which needs neither, is built
  ([SD-035](docs/helix/02-design/solution-designs/SD-035-a-person-added-while-the-host-runs.md) slices 0 to 6,
  on UMF 0.10.24) and ran on the dev workspace with one person; two people kept apart was tested on local
  PostgreSQL 18 only. Not built: slice 7, for an application whose rules name a group, and changing the host
  login's password without an outage, which needs UMF to accept two host logins.
- **People who are not workspace users.** Admission by an invitation that an application's operation
  creates, for users of the Databricks account with no workspace access (guests of the account's identity
  provider), is designed in
  [SD-034](docs/helix/02-design/solution-designs/SD-034-people-admitted-by-invitation.md) (proposed). The
  Databricks host's join route and invited door are built and have never run against a workspace; the local
  host admits fixture outside people through the same door. Not built: merging an invitation into a roster or
  group admission, a join page that asks for a role's fields, invited people with UMF tables on Databricks, and a
  workspace run with a guest.
  A Databricks App signs people in through the platform, so batten has no sign-in of its own there. The
  embedded host on a container platform, outside Databricks Apps, is designed in
  [SD-038](docs/helix/02-design/solution-designs/SD-038-a-host-on-a-container-platform.md) (proposed) and not
  built. Its image guarantee holds only if CI alone builds the image from the generated `Containerfile`,
  only CI can push to the registry and the platform runs the image by digest; Batten does not enforce that.
  Sign-in through operator-registered OpenID Connect issuers, written for the host without Databricks and
  also holding for a host connected to a workspace, is designed in
  [SD-039](docs/helix/02-design/solution-designs/SD-039-sign-in-through-registered-oidc-issuers.md) (proposed, not built).
- **An identity directory, remaining work.** `batten.directory` ships a read-only port for the current
  person, other people and groups, an in-memory provider that the local host fills from its own people
  and groups, and a conformance suite for every provider (CONTRACT-036, slices 1 and 2 of
  [SD-028](docs/helix/02-design/solution-designs/SD-028-identity-directory-provider.md)). Not built: the
  Databricks provider, which waits for a workspace check and for admission by group. Until then the Databricks hosts refuse an application that declares a directory.
- **Managing groups and their members.** No action creates or deletes a group, or adds or removes a member.
  [SD-032](docs/helix/02-design/solution-designs/SD-032-managing-groups-and-members.md) (proposed) designs
  four UMF actions for the local host, which change the table that is its identity store. Not built.
  Changing groups in Entra ID is parked: no safe credential for it is known for a Databricks App.
- **Row history an application's people read.** The audit record says what a call did, not which rows it changed. [SD-029](docs/helix/02-design/solution-designs/SD-029-row-history-an-applications-people-read.md) proposes a host-side capture of each row an action changes, and a `history` read over it for the records, roles and fields a release declares, limited to rows the person may see. Undo (SD-025) would use the same capture. Not built.
- **More example apps.** Four examples exist: the approval desk, the
  declarative time tracker (`examples/time-tracker`), `examples/capability-lab`
  and `examples/permission-approval`. Twelve more were specified
  (service intake, case tracker, evidence library, document review, entity
  directory, knowledge assistant, inbox triage, data reconciliation, scheduled
  digest, access attestation, service handoff); those specifications were
  removed from the tree and remain in git history before the 0.1.0a3 reset.

## Records for agent applications

Accepted in #78. SD-010 slices 1 to 5 are built (above).

- [ADR-022](docs/helix/02-design/adr/ADR-022-the-agent-loop-is-tethers.md): Tether is the agent
  loop. `batten.tether` binds its model, policy, tools, audit and store to host capabilities, and
  mounts Tether's web API behind the host's gate.
- [CONTRACT-032](docs/helix/02-design/contracts/CONTRACT-032-operations-as-model-tools.md):
  declared operations as model tools through `Host.invoke`.
- [CONTRACT-033](docs/helix/02-design/contracts/CONTRACT-033-agent-sessions.md): agent sessions and
  agent workflows. These are a declared agent and its states, where the current state decides the
  tools offered and the prompt section. They are separate from UMF record workflows (ADR-020).
- [SD-010](docs/helix/02-design/solution-designs/SD-010-tether-agent-execution.md): the build plan,
  proved first in the approval desk.
- An amendment to
  [CONTRACT-024](docs/helix/02-design/contracts/CONTRACT-024-ai-model.md) routes agent tool and
  stream calls through an alias, with a per-alias identity mode (built).
- [CONTRACT-035](docs/helix/02-design/contracts/CONTRACT-035-resource-entitlements.md): resource
  entitlements, checked in `Host.invoke` and in an agent session (built). An application can also
  write an access record for its row rules while it runs (`batch_tables`), in the App and in a job
  on the Databricks hosts.

Small items found in the same
review, each its own change:

- **Readiness and observations (CONTRACT-001).** `Host.readiness()` returns the lifecycle state
  only (`packages/batten/src/batten/runtime/__init__.py:86`), not the `ReadinessReport`
  CONTRACT-001 describes. Outgoing `traceparent` covers declared connections and model
  providers, not SQL, storage or messages. These are gaps in building an existing contract.

## Design records kept

ADRs and contracts under `docs/helix/02-design/` describe the shipped packages
and the intended direction. ADR-005 (series/cohort compatibility), ADR-007
(quality ratchets), ADR-014 (reference-app specifications), CONTRACT-002
(boundaries and quality) and CONTRACT-011 (micro-app conformance) were removed:
the repository now has one version for all packages, plain CI instead of
ratchets, and no reference-app corpus. Remaining prose that cites those
identifiers is historical.
