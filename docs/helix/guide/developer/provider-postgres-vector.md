<!-- provider: batten.postgres.vector -->
<!-- store: The vector_items table of the PostgreSQL store family, using pgvector -->
<!-- evidence: Store tests ran on Lakebase (2026-12-09); keyword search has not run there; no recorded workspace run of the platform-extension option -->
<!-- helix:publish audience=developer page=provider-postgres-vector kind=reference voice=onboarding budget=350 reviewed=2026-12-30/evaluator-providers-3/85bbabd01bbe5ad9 -->
<!-- helix:source packages/batten-local/src/batten/postgres/vector.py sha256:182b9df53b711dca -->
<!-- helix:source docs/helix/guide/developer/vector-search.md sha256:f6b1975e999379e0 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-026-vector-search.md sha256:13161f6cbfe86e41 -->

# batten.postgres.vector

`PostgresVectorStore(source, scope)` stores items in the `vector_items` table of the PostgreSQL store family and ranks them
with pgvector. It is the Databricks provider of `batten.search.vector/1` and also runs against native PostgreSQL 18 locally.

## Configuration

- `PostgresVectorStore(source, scope, *, scan_timeout_ms=5000)`. `scan_timeout_ms` is 100 to 60,000.
- On the Databricks host, list `vector` in the `batten.postgres.stores` binding's `components`, declare `vector_search`,
  and the host builds the store. `DatabricksBindings.vector_limits` sets `Limits`.
- The `vector` extension is created by the provisioning identity during `stores-migrate`, never at runtime.
- On Lakebase the platform owns the extension's functions. Pass `--platform-extension vector` to `stores-migrate` on every
  run, and name `vector` in UMF's `toleratedExtensions` when UMF tables share the database.
- Keyword search needs migration 2 of the `vector` component. Run `stores-migrate` before starting hosts of this version.

## Minimal example

```sh
batten-databricks stores-migrate BUNDLE DEPLOYMENT --login ROLE --platform-extension vector
```

```python
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.vector import COMPONENT, PostgresVectorStore

source = ConnectionSource(SourceSettings(conninfo=dsn, schema="batten_store"))
await source.prepare([COMPONENT])
store = PostgresVectorStore(source, scope="my-app")
```

`scope` must match `[a-zA-Z][a-zA-Z0-9_.-]{0,63}`. See [PostgreSQL stores](postgres-services.md) for the source and migration
rules.

## Local testing

Run against native PostgreSQL 18 from pgserver (`tests/vector`, `tests/stores`). `tests/lakebase/lakebase_fake.py` imitates
the platform's roles and the Lakebase durability profile on a Unix socket. Use `cluster()` in a test, or
`python tests/lakebase/lakebase_fake.py up --state DIR` for a process.

## Known limits

- Ranking is exact and scans the collection per query, so it suits tens of thousands of items per collection (unmeasured).
  There is no approximate index. A persistent `unavailable` on `query` can mean the collection is too large to scan within
  `scan_timeout_ms`.
- On Lakebase every database role can execute pgvector's functions once the operator accepts the platform's ownership. The
  provisioning login can widen that by adding functions to the extension. The option is tested on local PostgreSQL only.
- To change a collection's dimensions, use a new collection id.
- Whoever can read an item can replace or delete it, and `permission_denied` on upsert or delete tells the caller the id exists.
