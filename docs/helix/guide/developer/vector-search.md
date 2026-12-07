# Vector search

`batten.vector` implements `batten.search.vector/1`
([CONTRACT-026](../../02-design/contracts/CONTRACT-026-vector-search.md)): an index per
declared collection with upsert, delete and top-k queries. Batten stores and ranks vectors;
it does not produce them. Use `batten.model` or your own embedder for that.

## Declare

```python
settings = {"vector_search": {"collections": [
    {"id": "docs", "dimensions": 768, "metric": "cosine", "filter_fields": ["kind", "year"]},
]}}
```

`metric` is `cosine` (default), `dot` or `l2`. Every score is higher-is-better: cosine
similarity, dot product, or minus the L2 distance.

## Use

```python
from batten.vector import Item, collection

docs = collection(context, "docs")
await docs.upsert([
    Item("memo-7", embedding, readers=["sam", "kim"], fields={"kind": "memo", "year": 2025}),
    Item("faq-1", other, readers=["*"]),                 # "*" is everyone
])
matches = await docs.query(query_embedding, k=5, filter={"kind": "memo"})
matches[0].id, matches[0].score, matches[0].fields
await docs.delete(["memo-7"])
```

- **Access.** Every item names the identities that may see its source record. A query only
  returns items whose `readers` include the caller or `*`; replacing or deleting an item the
  caller cannot read is `permission_denied`.
- **Vectors** must have exactly `dimensions` finite numbers (`invalid_value`). `fields` may
  hold only declared `filter_fields`, as strings, numbers, booleans or null; `filter` is
  equality on those fields.
- **Caps.** `k` above the host's `max_k` and batches above `max_batch` are `limit_exceeded`.
- Calls are audited as `vector:query|upsert|delete:<collection>` with the outcome, never
  vectors, fields or reader lists.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, VectorBindingConfig
from batten.vector import Limits
from batten.vector.sqlite import SqliteVectorStore

HostCapabilities(gate, capture, settings,
                 vector=VectorBindingConfig(SqliteVectorStore(path), Limits(max_k=100)))
```

`LocalApplication.vectors` carries the binding in the local host. Any object that satisfies
`batten.vector.Backend` can be bound.

### PostgreSQL (pgvector)

`batten.postgres.vector.PostgresVectorStore(source, scope)` stores items in the `vector_items`
table of the PostgreSQL store family (`batten.postgres`). On the Databricks host, list `vector`
in the `batten.postgres.stores` binding's `components` and declare `vector_search`; the host
builds the store (`DatabricksBindings.vector_limits` sets `Limits`). The extension is created
by the provisioning identity (`stores-migrate`), never at runtime; the store finds its schema
from `pg_extension` and qualifies every type and operator, because store transactions run with
`search_path = pg_catalog`.

A query ranks only items the caller may read, inside one statement, so asking for `k` returns
`k` readable items when that many exist. Not guaranteed: `readers` is a snapshot taken at
upsert, so revoking access to a source record does not change indexed items until the caller
upserts again; a person who can read an item can replace or delete it; and
`permission_denied` on upsert or delete tells the caller the id exists. To change a
collection's dimensions use a new collection id: rows with the old dimension are skipped, and
stay until deleted. A persistent `unavailable` on `query` can mean the collection is too
large to scan within `scan_timeout_ms` (default 5 s).

## Limits

- Both stores rank exactly by scanning the collection on every query: SQLite suits local use
  and small corpora and is single-machine; pgvector suits tens of thousands of items per
  collection (unmeasured) and has no approximate index.
- Filters are type-aware: `True` does not match `1`; null matches a missing field. Values with
  NUL or lone surrogates, non-finite numbers and components beyond float32 are refused.
- `readers` is supplied by the caller; it is not derived from a source record's grants.
- Vectors only; no keyword search.
