# PostgreSQL stores

Providers: the [PostgreSQL providers](providers.md) are the stores in this family that serve a capability. This page covers what they share; each provider page covers one store.

`batten.postgres` (in `novirhyza-batten-local`) is the family of stores that a deployed host
keeps in the application's PostgreSQL 18 database. It is native only: no portable package
imports it. The application's own records are a different thing: they go through the table
port, which the UMF provider answers (see [hosting](hosting.md)).

These components share one connection source, one schema and one migration runner:

| Component | Class | Module | Serves |
|---|---|---|---|
| `permissions` | `PostgresEventStore` | `batten.postgres.permissions` | the permission ledger ([permission requests](permission-requests.md)) |
| `messaging` | `PostgresMessageStore` | `batten.postgres.messaging` | queues and topics ([messaging](messaging.md)) |
| `notify` | `PostgresSendLedger` | `batten.postgres.notify` | the send ledger ([notifications](notifications.md)) |
| `realtime` | `PostgresRealtimeRelay` | `batten.postgres.realtime` | the cross-instance relay ([realtime](realtime.md)) |
| `vector` | `PostgresVectorStore` | `batten.postgres.vector` | pgvector search ([vector search](vector-search.md)) |
| `services` | `PostgresBindingStore` | `batten.postgres.services` | service binding revisions ([service binding](service-binding.md)) |
| `platform` | `PostgresLedger` | `batten.postgres.platform` | platform deployment claims, receipts and lease ([platform assets](platform-assets.md)) |
| `model` | `PostgresSpend` | `batten.postgres.model` | the tokens each model alias has spent ([AI model](ai-model.md)) |
| `transfers` | `PostgresTransferTokens` | `batten.postgres.transfers` | pending upload and download tokens ([hosting](hosting-local.md#move-files)) |
| `jobs` | `PostgresJobs` | `batten.postgres.jobs` | background job runs, their claiming instance and heartbeat, and schedule state ([jobs](jobs.md)) |
| `audit` | `PostgresAudit` | `batten.postgres.audit` | the host's audit record, append-only ([hosting](hosting-audit.md)) |
| `identity` | `PostgresPins` | `batten.postgres.identity` | whose each login is, where a group admits people ([hosting](hosting-identity.md#let-a-workspace-group-decide-who-may-enter)) |
| `settings` | `PostgresSettings` | `batten.postgres.settings` | a person's settings, including the warehouse choice ([governed data](governed-data.md)) |

Each module exports a `COMPONENT`: its name, ordered migrations and the extensions it needs
(`vector` needs the `vector` extension, or Lakebase's `lakebase_vector` where the database
offers that instead). On every run the migration takes EXECUTE on an extension's functions away
from PUBLIC and gives it to the runtime role ([vector search](vector-search.md)).

## Roles and schema

`migrate(admin_conninfo, schema, logins, components, *, password=None, adopt_roles=False, private_extensions=False, platform_extensions=())`
is the operator's step. In one transaction it takes an advisory lock (two concurrent runs
serialize), creates `<schema>_owner` and `<schema>_runtime` as `NOLOGIN` roles without
`SUPERUSER`, `BYPASSRLS`, `CREATEDB`, `CREATEROLE` or `REPLICATION` (with `adopt_roles` it
verifies roles made another way and refuses if any attribute differs), creates the schema,
grants each login `SET ROLE` to the runtime role without inheriting it, and applies every
migration not yet installed. A migration's digest is recorded, and a changed digest is a refusal. (Whether a newer
installed migration is additive is checked by `ConnectionSource.prepare`, below.) It returns the newest
version of each component and is idempotent. Failures are `ValueError` that name a cause
(or a SQLSTATE) and never the connection string.

The default schema is `batten_store`. `app_data`, `batten_guard`, `public`, `pg_*` and
`batten_guard*` names are refused. A migration may declare append-only tables: the runner
then installs triggers that refuse updates and deletes and grants the runtime role only
`SELECT` and `INSERT` on them (the permission ledger's events, the platform ledger's
requests and receipts, and the service binding store's `service_bindings` and
`service_activations` are such tables).

PostgreSQL 18 is required. Each run takes EXECUTE on the store trigger function away from
`PUBLIC`, so UMF tables can share the database. `platform_extensions` names extensions whose
functions stay open because the platform owns them ([vector search](vector-search.md)); the
names are kept in `store_platform_extensions`, and `prepare` logs them.

## The connection source

```python
from batten.postgres import ConnectionSource, SourceSettings, StoreFamily
from batten.postgres.notify import COMPONENT as NOTIFY
from batten.postgres.permissions import COMPONENT as PERMISSIONS

source = ConnectionSource(SourceSettings(conninfo=dsn, schema="batten_store"))
await source.prepare([PERMISSIONS, NOTIFY])   # refuses unless the database matches this code
family = StoreFamily(source, scope="my-app")  # scope is the deployment's artifact id
```

One `ConnectionSource` is one pool for every store of a process. `SourceSettings` sets the
pool size (default 1 to 8), the acquire timeout (5 s), statement and lock timeouts (5 s and
2 s) and connection lifetime (2,700 s, under Lakebase's one-hour token). `ConnectionSource`
takes a separate `password` argument, an async callable that fetches a fresh credential for
every new connection.

`prepare` never migrates. It checks the server is PostgreSQL 18, that the login can set the
runtime role, that the schema and the components' extensions exist and that every migration
this code knows is installed unchanged. A database that is ahead of the code is accepted
only when what is newer is additive, so an old instance keeps running during a rollout.

`run(work)` runs `work` in one transaction as the runtime role, with `search_path` set to
`pg_catalog` and the timeouts applied. `work` must be safe to run again: it may run up to
three times when the database fails before `COMMIT` (serialization failure, deadlock, lock
timeout, connection failure). A failure during `COMMIT` is `StoreUnavailable(ambiguous=True)`
and is never retried; each store decides what an ambiguous result means. Cancelling the
caller waits for the transaction to settle first. `StoreUnavailable` never carries native
text. `database_now` gives the database's time for stores whose protocol passes none.

A scope must match `[a-zA-Z][a-zA-Z0-9_.-]{0,63}`; every store keys its rows by it.

## What each store promises

Seven stores are providers of a capability, and each has a page that records what it promises:
[permission ledger](provider-postgres-permissions.md), [messaging](provider-postgres-messaging.md),
[send ledger](provider-postgres-notify.md), [realtime relay](provider-postgres-realtime.md),
[vector store](provider-postgres-vector.md), [service binding store](provider-postgres-services.md) and
[platform ledger](provider-postgres-platform.md). Those pages are the reference. These stores are components
without a provider page:

- **Person settings.** One row per application, person and setting name. The application
  column holds the family's scope. The value is text. The warehouse choice uses the name
  `warehouse` and stores the warehouse id; the row is not a grant. Version 1 is additive.
  The runtime role may read and replace a row and is not granted `DELETE`. A database
  failure is `unavailable`.
- **Audit record.** One append-only row for each audit frame, with the whole frame in `frame`
  (JSON). Version 1 is additive. `append` returns after the commit. The runtime role may insert
  and read. Only the operator command `audit-retention` removes rows ([audit](hosting-audit.md#remove-old-audit-rows)).

## On a deployed Databricks host

The host opens a store family only for components the admitted deployment's stores binding
lists, and refuses to serve unless every migration is installed. It never migrates. The
operator runs provisioning with `batten-databricks` (the provisioning DSN comes from the
operator's environment) before the host starts; the runtime login holds the runtime role
with `INHERIT FALSE, SET TRUE`. `BATTEN_LEDGER_KEY` is required when `permissions` is listed.
Connections to Lakebase use `verify-full` TLS (see the provider notes in
`packages/batten-local/src/batten/umf_postgres/README.md`).

## Tested, and not built

Tests run on SQLite where a store has a SQLite twin (person settings included; a Databricks
App's disk does not survive a restart, so the deployed host uses PostgreSQL) and on native PostgreSQL 18
(`tests/stores`, `tests/vector`, `tests/services`, `tests/permissions`). On the dev
workspace's Lakebase (2026-12-09, a serverless job, one identity, a database per test) the
messaging, notify, realtime, vector, service binding, platform ledger and concurrency
suites passed (59 tests on the last run); the ledger integrity, provisioning, privilege and
migration tests did not run there because they need a separate provisioner login or a
superuser. The first connection to a just-created Lakebase database can take about 15 s,
longer than the 5 s acquire timeout, so a store that opens a pool right after creating a
database should allow for that.

There is no graph store in `batten.postgres`: graph data is served by Truss (see
[graph data](graph-data.md)). Nothing here is a managed
service: the operator supplies the database, the logins and the key.
