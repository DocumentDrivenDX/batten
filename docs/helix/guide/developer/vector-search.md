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
`batten.vector.Backend` can be bound, which is where pgvector will go.

## Limits

- The SQLite store ranks exactly by scanning the collection on every query, so it suits local
  use and small corpora. It is single-machine. pgvector is not built.
- `readers` is supplied by the caller; it is not derived from a source record's grants.
- Vectors only; no keyword search.
