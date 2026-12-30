<!-- provider: batten.vector.sqlite -->
<!-- store: A SQLite file; exact ranking by scanning the collection -->
<!-- evidence: Local tests; single machine -->
<!-- helix:publish audience=developer page=provider-vector-sqlite kind=reference voice=onboarding budget=200 reviewed=2026-12-30/evaluator-providers-3/febe339520a4e068 -->
<!-- helix:source packages/batten/src/batten/vector/sqlite.py sha256:1346cf27676d43c2 -->
<!-- helix:source docs/helix/guide/developer/vector-search.md sha256:f6b1975e999379e0 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-026-vector-search.md sha256:13161f6cbfe86e41 -->

# batten.vector.sqlite

`SqliteVectorStore` is the local provider of `batten.search.vector/1`: an index per declared collection with upsert,
delete, top-k vector queries and keyword search. Batten stores and ranks vectors and does not produce them; use
`batten.model` or your own embedder.

## Configuration

`SqliteVectorStore(path)` takes the database file. Bind it with `VectorBindingConfig(store, Limits(max_k=100))`;
`LocalApplication.vectors` carries the binding in the local host. `Limits.max_k` and `max_batch` cap a call and
raise `limit_exceeded` above them. The application declares each collection with `dimensions`, `metric` (`cosine`,
`dot` or `l2`), `filter_fields` and `text` (keyword search, off by default).

## Minimal example

```python
from batten.capabilities import HostCapabilities, VectorBindingConfig
from batten.vector import Item, Limits, collection
from batten.vector.sqlite import SqliteVectorStore

HostCapabilities(gate, capture, settings,
                 vector=VectorBindingConfig(SqliteVectorStore(path), Limits(max_k=100)))

docs = collection(context, "docs")
await docs.upsert([Item("memo-7", embedding, readers=["sam"], fields={"kind": "memo"}, text="The lease runs to June.")])
matches = await docs.query(query_embedding, k=5, filter={"kind": "memo"})
```

## Local testing

This is the stand-in for [batten.postgres.vector](provider-postgres-vector.md). Tests are in `tests/vector`. Use fabricated
vectors and reader names.

## Known limits

- Every query scans the collection, so it suits local use and small corpora. It is single-machine.
- Keyword search matches items whose `text` holds every word you give, case folded. There is no stemming, phrase or prefix
  match, and scores from `search` are not comparable with `query` scores.
- `readers` is supplied by the caller, not derived from a source record's grants, and is a snapshot taken at upsert.
- Only a plain-text extractor ships for `extract_passages`.
