<!-- provider: batten.umf_postgres -->
<!-- store: PostgreSQL 18, through UMF's access layer -->
<!-- evidence: Tested on native PostgreSQL 18 and a TLS fake; Lakebase ran in part, with no recorded HostedConnection run -->
<!-- helix:publish audience=developer page=provider-umf-postgres kind=reference voice=onboarding budget=450 reviewed=2026-12-30/evaluator-providers-1/2a9269b8c2b0b22a -->
<!-- helix:source packages/batten-local/src/batten/umf_postgres/__init__.py sha256:fb312e8eea83f8a8 -->
<!-- helix:source docs/helix/guide/developer/hosting.md sha256:9885bddec831e851 -->
<!-- helix:source docs/helix/guide/developer/hosting-lakebase.md sha256:dfe9eb082a8978c1 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->

# batten.umf_postgres

`UmfTableProvider` answers the table port (`batten.tables.TablePort`) for an application's own records. It
turns an operation into a `umf.access/1` table request for the calling person and returns UMF's answer.
Compilation, persistence and table guards stay in UMF.

The provider first asks the host's identity check whether the actor may run `tables.<operation>`.
If not, it returns `DENIED` and sends nothing.

## Configuration

PostgreSQL 18 only. Startup never migrates: the model a process opens must be the one installed, or it refuses.

| Class | Database | Install |
|---|---|---|
| `LocalTables(data, model, authority)` in `batten.umf_postgres.local` | A pgserver cluster under `data/pgdata` | `local.initialize(...)`, run explicitly |
| `HostedTables(connection, model, authority, material)` in `batten.umf_postgres.hosted_tables` | Lakebase or an external PostgreSQL | The operator command `tables-migrate` |

`HostedTables` reads the installation that `tables-migrate` stored in the `batten_tables` schema and takes
its cursor and outcome secrets from `BATTEN_HOST_MATERIAL` (base64url) through `host_material(raw)`.
`LocalTables` refuses a data directory that was not initialized or whose model digest differs from the
installed one.

## Minimal example

The approval desk uses this provider. Its quickstart creates a fabricated local cluster and runs one operation
as a fixture actor:

```sh
pip install --pre novirhyza-batten-approval-desk
batten-approval init
batten-approval call --actor alex --operation list
```

In code, build `UmfTableProvider(factory, authority)` (or `create_umf_provider`), `await provider.prepare()` once,
then call `execute(actor, operation, inputs, key=..., phase=..., mutation=...)`. `aclose()` drops the binding.
Calling `execute` before `prepare` raises `RuntimeError`.

## Local testing

`LocalTables` is the local provider and the stand-in for hosted tests: a real PostgreSQL 18 cluster from
pgserver, started under your data directory. Both classes run the same `TablePort` conformance cases. The
tests are `tests/umf_postgres` and `tests/relational`. They need native PostgreSQL, so CI runs them in the
integration job.

## Known limits

- Hosted tables are tested against a TLS fake on native PostgreSQL. The multi-row worker ran on Lakebase over a
  plain DSN; the `HostedConnection` path has not run on a workspace.
- On Lakebase, the install is refused until the operator names the platform's functions, roles and extensions
  in UMF's tolerated lists. This was rehearsed there; a recorded workspace run remains.
- On Lakebase the platform's superuser role holds every right with grant option on the application's tables, so
  it can change audit rows.
- A model field of a type the pinned table operations cannot carry, such as `json`, is refused at install.
- The D1 candidate in `novirhyza-batten-d1` is a different provider and has run only against local sqlite3.

Read [hosting](hosting.md) for the hosts that bind this provider.
