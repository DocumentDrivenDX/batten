# batten.umf_postgres

The shipped PostgreSQL provider of the table port (`batten.tables.TablePort`,
interface `batten.data.relational/1`). It carries an operation to UMF's access layer
(`umf_access`) and returns UMF's answer; compilation, persistence and the guards on
tables stay in UMF. The package is part of `novirhyza-batten-local`; the contract is
[CONTRACT-012](../../../../../docs/helix/02-design/contracts/CONTRACT-012-local-operation-host.md)
and the hosting guide is
[hosting](../../../../../docs/helix/guide/developer/hosting.md). Every module named here
is listed in `scripts/public-api.json`.

PostgreSQL 18 only. Startup never migrates: the model a process opens must be the one
installed, or it refuses.

## The provider

`UmfTableProvider(factory, authority)` (`create_umf_provider` is the same call) turns
`execute(actor, operation, inputs, *, key, phase, mutation)` into a `umf.access/1` table
request for the person `actor.subject`. It first asks `authority` (an
`batten.contracts.Identity`) whether the actor may `tables.<operation>`; if not it
returns `{"error": {"code": "DENIED"}}` and sends nothing. `prepare()` builds the
`NativeBinding` once, off the event loop; `aclose()` drops it. `execute` before `prepare`
raises `RuntimeError`.

`NativeBinding` (a `schema`, a `module` and `for_identity(SessionIdentity)`) and
`AuthenticatedTransport` (`execute(request)`) are the two protocols the provider needs.

## Where the database is

| Class | Database | Install | Module |
|---|---|---|---|
| `local.LocalTables(data, model, authority)` | a pgserver cluster under `data/pgdata` | `local.initialize(data, model, configuration, people, memberships)`, run explicitly | `batten.umf_postgres.local` |
| `hosted_tables.HostedTables(connection, model, authority, material)` | Lakebase or an external PostgreSQL | operator command `tables-migrate` | `batten.umf_postgres.hosted_tables` |

Both expose `provider`, `open()`, `subjects` and `aclose()`, and run the same `TablePort`
conformance cases. `LocalTables` refuses to open a data directory that was not
initialized, or whose model digest differs from the installed one. `HostedTables` reads
the installation that `tables-migrate` stored in the `batten_tables` schema (only the
runtime login is granted `SELECT` on it) and takes its 64 cursor and outcome secret bytes from
`host_material(raw)`, which decodes `BATTEN_HOST_MATERIAL` (base64url) and never echoes
the value.

A model is one module with any number of tables. Row rules that cross tables (`related`,
`via`) are enforced by PostgreSQL for every command; CONTRACT-035 rule 6 says how to use
them to exclude a person. The install refuses a field the pinned table operations cannot
carry, such as `json`.

### The application's batch actor

UMF keeps one registry of native roles for people and one for batches. Both classes leave the
batch registry empty unless they are opened with one of two declarations, and both use its one entry.
(`HostedTables(people=False)`, for a job, fills it too, and leaves the other registry empty.)

`batch=` (`batten.tables.batch.BatchDeclaration`) lists the table commands the application runs as
itself. Then `provider` refuses the listed writes to every actor, and `tables.batch` runs the listed
commands as the installed batch role. A listed read still runs through `provider` as the person who
asks, under their own row rules. `tables.batch` checks no
caller, live call or grant: a host binds it (`BatchTablesBindingConfig`) and never hands it to an
application's execution, which gets `provider`. An application reaches it from a hook, with
`context.batch_tables()`; see the
[hosting guide](../../../../../docs/helix/guide/developer/hosting.md).

`entitlements=True` lets them read the application's entitlement rows
(`entitlement_rows(table, subjects, ids)`, CONTRACT-035) as that role, never as the person. Neither declaration gives what the other does. `local.worker_entitlements`
reads them for a prepared release.

With either declaration a hosted login must be allowed to act as the batch role. No install grants
that: an operator runs `tables-migrate --grant-batch` (`local.tables.grant_batch`) once, and
`HostedTables` does not open without it.

### Hosted connections

`hosted.HostedConnection` is the one place a deployed host reaches PostgreSQL: it checks
TLS, asks `password` for a fresh credential on every connection (Lakebase; a DSN deployment keeps its password in the DSN) and retries only a connect that
failed before a session existed (so a retry never repeats a write; a rejected password
calls `invalidate` and retries once). Build one with `lakebase_connection(endpoint,
credentials, *, root_cert=None)` or `dsn_connection(dsn)`. Both require
`sslmode=verify-full`; `require_tls_dsn` is that check. `root_cert=None` verifies against the
`certifi` bundle batten ships; a path replaces it with that file (`BATTEN_LAKEBASE_CA_FILE` on
the Databricks hosts). `NotConnected` is raised when no session was established.

### Operator steps

`local.provision` creates the three `NOLOGIN` guard roles (`create_guard_roles`, or
`adopt` roles made another way and verify their attributes), grants the runtime login
`SET ROLE` to the runner without inheriting it, and to the batch role too when the release
declares entitlements (`grant_runtime`), creates a Lakebase
service-principal login (`create_login_role`) and reports what provisioning needs
without creating anything (`preflight`). `local.tables` installs (`install_tables`) and
upgrades (`plan_upgrade`, then `apply_upgrade` with the digest the operator saw).
`batten-databricks tables-migrate` drives these; see the command's `--install`, `--plan`,
`--approve-digest` and `--expected-head` options. An upgrade may change the installed
configuration only in UMF's three tolerated lists, in a migration that does nothing else
(`tolerated_change`); `describe_prepared_upgrade` shows the names before anyone approves.
`prepare_install` and `prepare_upgrade` build the files a prepared install and a prepared upgrade
take, without a database (`batten-databricks tables-prepare`), and refuse a model with seed sets
(`refuse_seed_sets`).

## Generated routes

The `generated*` modules bind routes from artifacts UMF issued, all behind the host's
admission, permission and audit gates:

| Module | Public names | Routes |
|---|---|---|
| `generated` | `GeneratedNativeBinding`, `GeneratedUmfExecution` | generated native execution through issued host scopes |
| `generated_read`, `_v2`, `_v3` | `GeneratedReadBinding[V2/V3]`, `GeneratedReadExecution[V2/V3]` | read-only generated algebra, three versions |
| `generated_batch` | `GeneratedBatchBinding`, `GeneratedBatchExecution`, `GeneratedBatchRequest` | request-scoped primary-key batches |
| `generated_command` | `GeneratedCommandExecution`, `GeneratedCommandRoute` | declared table commands |
| `generated_relationship` | `GeneratedRelationshipRoute`, `GeneratedRelationships` | one-hop lookups through two batches in one snapshot |
| `generated_table` | `GeneratedTableBinding`, `GeneratedTableExecution` | ordinary, key-batch and planned connection routes on one binding |

`batten.umf_postgres` resolves the batch, command, relationship and table names lazily, so
importing the package does not load the generated provider.

## Prepared applications

`local.prepared` (`PreparedCommand`, `load_prepared`, `GuardedPostgres`) executes one
reviewed guarded command pinned by digest in an isolated PostgreSQL store; `local.app_engine`
(`AppEngine`, `AppEnginePostgres`) runs a whole application's actions, decided by a Python engine the
operator installs; `local.hosted_engine` (`HostedEnginePostgres`, `require_tls_dsn`) is the
external-PostgreSQL binding of that store.

## What is not proven

Hosted PostgreSQL by DSN and Lakebase are tested against a TLS fake on native PostgreSQL.
The install is refused on Lakebase today (UMF reports `external-authority-present`), so no
relational case has run on a workspace; see `docs/services.json` for the recorded state.
