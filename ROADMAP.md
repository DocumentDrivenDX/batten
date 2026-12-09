# Roadmap

What Batten does today is in the [README](README.md). This file lists what is
designed but not built. Nothing here is a claim about the current release.

## Not built yet

- **Lintel GraphQL on the approval desk.** The optional adapter ships
  (`batten.lintel`, the `lintel` extra of `novirhyza-batten-local`, pinned to
  `lintel-api==0.1.0a6`), but the approval desk does not mount it. Still to build:
  a read API over the approval desk under `/apps/approval-desk/graphql`, with host
  composition constructing the adapter. Generic core and ASGI code stay free of
  Lintel and GraphQL imports, and resolvers never call providers around
  admission, permissions or audit. Its promises are in CONTRACT-016.
- **Arras against a running service.** Two ontology adapters ship: `batten.ontology.arras`
  (in-process) and `batten.ontology.arras_http` (an Arras host's operator surface, for the
  Databricks host). Both are tested against stand-ins or a fake Arras host, not a running Arras.
  Not built: the Arras host on Databricks itself (Arras ships no server and its owner is not
  decided; the interface it must meet is in the ontology guide), a run against real Arras, and
  a workspace run of the forwarded person token reaching it. Arras has no adapter over Batten's
  tables, so relational and ontology data stay separate stores.
- **Truss graph storage.** The Truss store (`batten.truss.graph`) and the Databricks host binding are built against Truss's graph interface (DocumentDrivenDX/truss#69), run on a local PostgreSQL 18 only. The `umf-truss` extra is not declared: it waits on a published Truss release that carries the interface (0.0.57) and resolves with Batten's pins (ADR-017). Not run on Lakebase, where creating Truss's roles is unprobed.
- **Tether agent execution** and scoped retrieval.
- **ux-builder binding** for design artifacts. UI today is the authored
  TypeScript app in `examples/approval-desk`.
- **Jobs and schedules, remaining work.** `batten.jobs` ships (local SQLite and
  supervisor, Databricks Jobs backend; ADR-018). The Databricks job entry point
  ships but is untested. Not built: a cron-driven tick, owner confirmation of a
  schedule, and any run against a real workspace.
- **Notifications, remaining work.** `batten.notify` ships SMTP and generic HTTPS JSON backends, an in-memory send ledger and a PostgreSQL send ledger that the deployed Databricks host builds from the stores binding (tested on native PostgreSQL, never on a workspace). Not built: groups, delivery tracking, vendor adapters, the PostgreSQL ledger on the local host, and any run against a real relay, provider or workspace.
- **Graph data, remaining work.** `batten.graph` ships with a SQLite store. Not built: a published `umf-truss` dependency for the Truss provider, non-scalar property types, and a shared transaction with relational data.
- **Realtime, remaining work.** `batten.realtime` ships a broker with operator audiences, a ledger-checked server-sent-events route (local host and the deployed Databricks host), the `Relay` seam and a PostgreSQL relay that the Databricks host builds from the stores binding for several instances (tested on native PostgreSQL only). Not built: any run on a Databricks workspace, a dropped-message signal to viewers, browser client subscription, and UMF payload types.
- **Governed data, remaining work.** `batten.governed` ships a Databricks SQL executor and a local SQLite catalog. Not built: a run against a workspace, token acquisition and refresh for each person, joins and aggregates, and lineage.
- **AI model, remaining work.** `batten.model` ships aliases, budgets and two HTTPS providers. Not built: a run against a live service, durable spend, streaming, tool use and the `mcp` path for model-started writes.
- **Vector search, remaining work.** `batten.vector` ships a SQLite store and a pgvector store (`batten.postgres.vector`, opt-in locally and built by the Databricks host; not run on a workspace), both with exact ranking. Not built: an approximate index, deriving `readers` from a source record's grants, and keyword search.
- **Messaging, remaining work.** `batten.messaging` ships queues, topics and a SQLite store. `batten.postgres.messaging` is the PostgreSQL store the Databricks host builds (the hosted worker's use of it ran on a workspace, below). The local prepared-app host (profile `umf.app.local-postgres/2`) applies several row changes, selector effects (including stepping with a cursor) and staged messages in one transaction (SD-006). The hosted worker (`umf.app.hosted-postgres/2`) stages into the stores-schema outbox that `PostgresMessageStore` consumers read, written and tested on native PostgreSQL. The worker was run on a PostgreSQL 18 Lakebase Autoscaling project on the dev workspace (stores migration, outbox link, multi-row apply with a message, lookup, rejection, step, stage gate, concurrent writers), and as a Databricks App on `ashlar-dev` (Studio PR #8's hosted `/2` worker): invoke, replay, lookup, `not_found`, a recorded rejection and its replay, a staged message, and a stage grant revoked (`permission_revoked`, nothing written). The job `--issued-at` format was not exercised (no job was run), and the App run did not step (Studio emits no stepping; the Lakebase run did). The Databricks host asks the permission ledger for `messaging/stage/<resource>` before an action stages (the local host has no ledger and trusts the prepared declaration). `batten.umf_postgres.local.consumer.OutboxConsumer` reads the local outbox (at least once; a handler is code the operator supplies, there is no CLI). Receipts are pruned only by the operator command `batten-databricks receipts-prune` (schema owner login); nothing schedules it. Not built: operator redrive, topology reconciliation, scheduling across tenants, a host-owned consumer loop, profile digest pinning, and UMF-qualified payload profiles.
- **Platform assets, remaining work.** `batten.platform` ships manifests, plans, approval, apply, receipts, recovery and inspection with a local files provider and a Databricks bundle provider (operator CLI, PostgreSQL ledger, minimal initialization phases; not run on a workspace). Not built: destroy and ownership transfer, migration phases, reading approvals from the permission ledger, and externally attested receipts.
- **Service binding, remaining work.** `batten.services` ships records, resolution, evidence, binding revisions and checked use over an operator-supplied catalog. Not built: discovery through Arras, transport accessors for graph, table, api and messaging bindings, retirement with dependents and drain, and UMF validation of contracts and descriptors.
- **Operator approval of what an application only declares.** Egress now refuses every host until the operator approves it and pairs each secret with its hosts. Notification recipients and volume now have operator ceilings. The persistent permission ledger is built (CONTRACT-027).
- **Permission requests, remaining work.** `batten.permissions` ships the ledger, extraction, admission and a use-time check for every capability that carries a permission key. The PostgreSQL store, the operator CLI (`batten-databricks permissions`, including `orphans` and `prune`) and a minimal approval app with a static role table ran on the dev workspace against Lakebase (2026-12-09), except `orphans`, `prune` and a credential that needs two approvers. Not built: approver notifications, workspace-group roles, a history view and the grant ID in audit frames. Platform plan approval and service `may_bind` are operator actions with their own records.
- **Databricks providers for every capability** ([inventory](docs/helix/02-design/solution-designs/SD-002-databricks-provider-inventory.md)). The deployed Databricks host now builds capabilities and runs operator-supplied hooks behind the permission ledger (tested with fakes, and run as an App on the dev workspace on 2026-12-09 with a stand-in for the Studio worker), and the stock command line can start a release whose only operator input is the PostgreSQL ledger (the `batten.postgres.stores` binding, tested on a local PostgreSQL and run on Lakebase from an App, 2026-12-09); most other state is SQLite or in memory. The services must run on Databricks. Every risky request must go through the approval ledger: local default-allow with a log, and on Databricks an operator CLI and a minimal approval app (run on the dev workspace against Lakebase, 2026-12-09, with one static one-hour credential; no requests table or dashboard). Today only governed data, scheduled jobs, background runs, secrets and the AI model have a Databricks provider. Relational data on Lakebase is built (`batten.lakebase`, `HostedConnection`, `HostedTables`, `tables-migrate`) and tested against a TLS fake on native PostgreSQL, never on a workspace. Graph data on Truss is built (`batten.truss.graph`, `graph_binding`) and run on a local PostgreSQL only. Without one: object storage, messaging, platform assets, service binding, ontology, notifications, network egress, vector search and the headless browser.
- **Headless browser, remaining work.** `batten.browser` ships the client, admission rules, limits, throttle, uniform refusals, output checks and the conformance catalogue. The local host has a provider (`batten.chromium`) and the Databricks host builds it from an operator binding. Not built: any run on a Databricks workspace (the probe `scripts/probes/browser_probe.py` is written, not run; whether Chromium starts there, with or without its sandbox, is unknown), a pinned browser build, scripted interaction, login flows, application-supplied HTML, and attestation of a third-party rendering service.
- **Declarative coverage.** An application should declare records, CRUD, forms, workflows, a chat assistant and a graph with no code; capabilities are reachable today only from procedural hooks. See [SD-003](docs/helix/02-design/solution-designs/SD-003-declarative-coverage.md) and the proposed effects contract (CONTRACT-030). Workflows should use UMF's workflow declarations (0.10.13 and later; this repository pins 0.10.8) with Batten as the consumer (ADR-020); conversations and graph projection are not designed. The reference application, a case tracker, is scoped in [SD-004](docs/helix/02-design/solution-designs/SD-004-reference-application.md).
- **TypeScript hooks.** CONTRACT-003 allows Python or TypeScript application-local hooks. Slice 1 of [SD-007](docs/helix/02-design/solution-designs/SD-007-typescript-hooks.md) is built on the local host: `batten.nodehook.node_hook` runs a digest-admitted ES module in a Node process per call, with egress, storage and jobs in the capability table (tested on Node 22.22.0 on macOS only; on Node 22 the permission model does not deny network access). Not built: models, browser, notify, realtime and assets in the table, the `.d.ts` package, and admission on the Databricks host.
- **Object storage on Databricks, remaining work.** The Unity Catalog Volumes adapter and its Files API transport are built and tested against a fake Files API only; nothing has run on a workspace, so it is not recorded as a provider. Conditional writes (`create_only`, `conditional_replace`, `conditional_delete`) are refused until probes P1 and P2 show the service enforces them at commit; atomic publication, resumable uploads and sealed cursors are not built; the host does not yet construct the provider from an operator document at startup. Other remote object stores do not exist.
- **Production identity.** The local host uses loopback development identities;
  the Databricks Apps host admits only the users an environment lists explicitly
  and allows each the operations their declared roles permit. Group claims and a
  general identity provider are not built.
- **More example apps.** Four examples exist: the approval desk, the
  declarative time tracker (`examples/time-tracker`), `examples/capability-lab`
  and `examples/permission-approval`. Twelve more were specified
  (service intake, case tracker, evidence library, document review, entity
  directory, knowledge assistant, inbox triage, data reconciliation, scheduled
  digest, access attestation, service handoff); those specifications were
  removed from the tree and remain in git history before the 0.1.0a3 reset.

## Design records kept

ADRs and contracts under `docs/helix/02-design/` describe the shipped packages
and the intended direction. ADR-005 (series/cohort compatibility), ADR-007
(quality ratchets), ADR-014 (reference-app specifications), CONTRACT-002
(boundaries and quality) and CONTRACT-011 (micro-app conformance) were removed:
the repository now has one version for all packages, plain CI instead of
ratchets, and no reference-app corpus. Remaining prose that cites those
identifiers is historical.
