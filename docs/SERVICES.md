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

| Capability | Interface | Status | Providers today | Contract |
|---|---|---|---|---|
| Object storage | `batten.storage.objects/1` | shipped | local filesystem (`batten.storage.local`) | CONTRACT-006 |
| Relational data | `batten.data.relational/1` | shipped | local PostgreSQL 18 (`batten.umf_postgres`) | CONTRACT-001 |
| Identity | `batten.identity/1` | shipped | loopback development identities (`batten.asgi`) | CONTRACT-001 |
| Messaging | `batten.messaging.channels/1` | shipped | local SQLite store (`batten.messaging.sqlite`) | CONTRACT-007 |
| Secrets | `batten.secrets/1` | shipped | local files (`batten.secrets.file`) | CONTRACT-014 |
| Network egress | `batten.network.egress/1` | shipped | HTTPS over the standard library (`batten.network.egress.https`) | CONTRACT-015 |
| Platform assets | `batten.platform.assets/1` | shipped | local files (`batten.platform.local`) | CONTRACT-010 |
| Governed data | `batten.data.catalog/1` | shipped | Databricks SQL (`batten.governed.databricks`), local SQLite catalog (`batten.governed.sqlite`) | CONTRACT-017 |
| Graph data | `batten.data.graph/1` | shipped | local SQLite file (`batten.graph.sqlite`) | CONTRACT-018 |
| Ontology | `batten.ontology/1` | shipped | Arras adapter (`batten.ontology.arras`) | CONTRACT-019 |
| Scheduled jobs | `batten.jobs.schedules/1` | shipped | local SQLite store and supervisor (`batten.jobs.sqlite`), Databricks Jobs (`batten.jobs.databricks`) | CONTRACT-020 |
| Background runs | `batten.jobs.runs/1` | shipped | local SQLite store and supervisor (`batten.jobs.sqlite`), Databricks Jobs (`batten.jobs.databricks`) | CONTRACT-021 |
| Notifications | `batten.notify/1` | shipped | SMTP email (`batten.notify.smtp`) | CONTRACT-022 |
| Realtime channels | `batten.realtime.channels/1` | shipped | in-memory broker with server-sent events (`batten.realtime.sse`) | CONTRACT-023 |
| AI model | `batten.model/1` | shipped | Anthropic Messages and chat-completions over HTTPS (`batten.model.https`) | CONTRACT-024 |
| Headless browser | `batten.browser/1` | designed | none | CONTRACT-025 |
| Permission requests | `batten.permissions/1` | shipped | SQLite event log (`batten.permissions.sqlite`) | CONTRACT-027 |
| Vector search | `batten.search.vector/1` | shipped | local SQLite store with exact ranking (`batten.vector.sqlite`) | CONTRACT-026 |
| Service binding | none declared | shipped | catalog records and a SQLite binding store (`batten.services.sqlite`) | CONTRACT-009 |

No capability is in `requested` status now; the section on requests below says how to add one.

**Versions.** A major version changes only for a breaking change; additive changes keep
the same major. A provider lists the majors it supports in `providers`.

**Settings.** A capability points at a JSON Schema for its requirement `settings` through
`settings_schema`. The three shipped capabilities have one: object storage uses
`storage.schema.json`, and relational data and identity take no settings in version 1.
The designed capabilities' schemas describe a first design and have no implementation
behind them.

## Modules

| Module | Import | Package | What it does | Does not do |
|---|---|---|---|---|
| Operation contracts | `batten.contracts` | `novirhyza-batten` | Value types and ports: `Actor`, `Operation`, `OperationCall`, `OperationOutcome`, `Identity`, `Observations`, `Execution`, `HostConfig`, `HostServices` | Implements nothing; no native imports |
| Host runtime | `batten.runtime` | `novirhyza-batten` | `Host` and `create_host`: admission, identity checks per operation, audit capture, bounded concurrency and timeouts, dispatch, scope draining | Does not authenticate users, store data or serve HTTP |
| Table port | `batten.tables` | `novirhyza-batten` | `TablePort`: `prepare`, `execute`, `aclose` | No provider |
| ASGI transport | `batten.asgi` | `novirhyza-batten` | `create_app`, `create_registry`, local identities and sessions | Loopback development only |
| UMF/Weft provider | `batten.umf_postgres` | `novirhyza-batten-local` | `UmfTableProvider` over UMF/Weft tables on PostgreSQL 18, with generated read, batch, command, relationship and connection routes | PostgreSQL 18 via pgserver only |
| Local host | `batten.hosting.local` | `novirhyza-batten-local` | `LocalApplication`, `LocalSettings`, `LocalRuntime` | Not an embedded or production host |
| Capability wiring | `batten.capabilities` | `novirhyza-batten` | Admits declared secrets, connections, ontology, jobs, schedules, notification channels, a graph, realtime channels, governed tables, model aliases, vector collections, message channels, platform assets and service bindings against operator bindings; per-invocation contexts bound to a live scope with required audit; application hooks | Does not load host profiles |
| Jobs | `batten.jobs` | `novirhyza-batten` | Declared jobs and schedules: idempotent start by run key, cron and ISO interval recurrence in a zone, catch-up, pause, access recheck, a supervisor, an in-memory and a SQLite store, and a Databricks Jobs backend | Databricks backend not run against a workspace; Databricks job entry point untested against a workspace; no cron command |
| Notifications | `batten.notify` | `novirhyza-batten` | Declared channels: templated messages to addressable identities, idempotent by key, rate limited, audited without the body, an SMTP backend and an in-memory outbox | No chat backend; keys and rate windows are in memory; SMTP not run against a relay |
| Graph | `batten.graph` | `novirhyza-batten` | Declared property graph: typed nodes and edges, atomic changes with version preconditions and idempotent receipts, exact edge reads, history, committed change feed, a SQLite store | No Truss backend; single machine; values not checked against UMF types |
| Realtime | `batten.realtime` | `novirhyza-batten` | Ephemeral channel broadcast: bounded in-memory broker, application and per-user scope, rate limit, at-most-once delivery, an SSE route for a viewer's session | Single process; no multi-host provider; browser client does not subscribe |
| Governed data | `batten.governed` | `novirhyza-batten` | Declared tables read and changed as the signed-in person through parameterized operations over declared columns; service identities refused; Databricks SQL executor and a local SQLite catalog | Databricks executor not run against a workspace; no free-form SQL; host supplies each person's token |
| Model | `batten.model` | `novirhyza-batten` | Declared aliases: bounded messages, output cap, token budget per window, schema-checked structured output, audit of token counts without text, Anthropic and chat-completions providers | Providers not run against live services; spend in memory; text only |
| Vector | `batten.vector` | `novirhyza-batten` | Declared vector collections: upsert, delete and top-k queries with equality filters, three metrics, per-item reader lists, host caps, an exact SQLite store | No pgvector backend; brute-force scan; reader lists supplied by the caller |
| Messaging | `batten.messaging` | `novirhyza-batten` | Declared queues and topics: idempotent publish, leased competing consumers, ack, delayed retry, reject, lease extension, topic fan-out, bounded payloads, UTF-8 JSON codec, durable SQLite store | No PostgreSQL store; no transactional publish; no redrive; single machine |
| Platform assets | `batten.platform` | `novirhyza-batten` | Manifest validation, hash-bound plans, operator approval, idempotent apply with signed receipts, recovery by observation, inspection of readiness and grants, local files provider, SQLite ledger | No Databricks provider; no destroy or migration; operator-key receipts |
| Service binding | `batten.services` | `novirhyza-batten` | The five service records, exact resolution with no fallback, evidence, cycle detection, host-issued binding revisions, use that rechecks catalog, provider and grants, SQLite store | No Arras discovery; no transport accessors; no retirement drain |
| Permission requests | `batten.permissions` | `novirhyza-batten` | Requests derived from a manifest, hash-chained ledger of decisions and grants, risk-class routing, no self-approval, narrowing-only conditions, two approvers for credentials, envelopes, revocation and expiry, fail-closed use check, SQLite event log | Graph writes, ontology and services checked at admission only; no approver interface; no PostgreSQL store |
| Lintel GraphQL exposure | `batten.lintel` | `novirhyza-batten-local[lintel]` | GraphQL exposure of admitted operations, through the host's gates | CONTRACT-016; not mounted on the approval desk |

Twelve further modules from [architecture.md](helix/02-design/architecture.md) are listed
as designed: UMF validation, packaging, testing, workers, PostgreSQL services, Lakebase,
Databricks, gateway, Arras, Tether, MCP and the browser client. Two architecture names
are superseded: `batten.dev` is `batten.hosting.local`, and `batten.tables` ships as the
table port plus the UMF/Weft provider.

## Where each service is documented

| Service | Consumer-facing doc | Contract |
|---|---|---|
| contracts, runtime, tables, ASGI, relational data, identity | `guide/developer/hosting.md`, README quickstart | CONTRACT-001 |
| Object storage | `packages/batten-storage/README.md` | CONTRACT-006, CONTRACT-100 |
| UMF/Weft provider, local host | `guide/developer/hosting.md`, `example-approval-desk.md` | CONTRACT-012 |
| Ontology | `docs/helix/guide/developer/ontology.md` | CONTRACT-019 |
| Secrets, network egress | `docs/helix/guide/developer/secrets-and-egress.md` | CONTRACT-014, CONTRACT-015 |
| Scheduled jobs, background runs | `docs/helix/guide/developer/jobs.md` | CONTRACT-020, CONTRACT-021 |
| Lintel exposure | `packages/batten-local/README.md` | CONTRACT-016 |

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
