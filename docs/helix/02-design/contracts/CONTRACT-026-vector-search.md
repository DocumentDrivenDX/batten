---
ddx:
  id: CONTRACT-026
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.search.vector.settings
      version: "0.1.0"
      title: Vector search requirement settings
      path: docs/helix/02-design/schemas/vector-search.schema.json
      schemaFormat: json-schema
---

# CONTRACT-026: Vector search

**Contract ID**: CONTRACT-026
**Type**: host capability, built in `batten.vector`
**Version**: 0.2.0 (adds keyword search and the extractor port); capability `batten.search.vector/1`
**Related**: PRD FR-26; CONTRACT-003/004

## Purpose

Index text and records and search them by meaning or keywords, returning ranked matches the caller is allowed to see.

## Scope and Boundaries

Version 1 is an index per declared collection, upsert and delete of documents, and top-k queries with a filter, by vector or by the words of an item's text. Embedding model hosting is `batten.model/1`'s concern. Cross-collection joins, reranking, and combining vector and keyword results into one ranking are outside version 1.

Built in `batten.vector`; see [the guide](../../guide/developer/vector-search.md). Two providers rank exactly: a SQLite file (`batten.vector.sqlite`) and pgvector on PostgreSQL 18 (`batten.postgres.vector`), built by the Databricks host from the stores binding and opt-in locally; neither has an approximate index, and the pgvector store's tests ran on a Databricks Lakebase (2026-12-09, `scripts/workspace_stores.py --job` and `scripts/workspace_apps.py --pytest`), but the deployed host has not served it. Differences from the first design: the host settings key is `vector_search` (its value holds `collections`); an `Item` is `{id, vector, readers, fields}` where `readers` lists the identities that may see the source record, or `*` for everyone; `query(vector, *, k, filter)` filters by equality on declared `filter_fields` and returns matches `{id, score, fields}` with a higher-is-better score for every metric (cosine similarity, dot product, or minus L2 distance); `upsert` and `delete` return counts.

## Normative Surface

`vector-search.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.search.vector, version: '1'}`. `collections` is a list of `{id, dimensions, metric, filter_fields, text}`. `text` (default false) lets items carry text and turns on `search`; it appears in the collection's permission request. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.search.vector.collection(context, id)` returns a `Collection` with `upsert(items)`, `delete(ids)`, `query(vector, *, k, filter)` and, for a collection that declares `text`, `search(text, *, k, filter)`. `Item.text` is optional, at most 65,536 characters. A provider keeps only what it needs to match and rank the text, and no call returns it: the source record or object holds the document. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. Every item carries the access information the provider needs to hide it from people who may not see its source; a query never returns an item the caller cannot read.
2. Vectors must match the collection's dimensions.
3. `query` is bounded by `k` and a host cap; upsert and delete are bounded by a host batch cap.
4. The first shared provider is pgvector on PostgreSQL 18, which the local pgserver build already includes. It ranks exactly in SQL and applies the reader rule in the same statement as `ORDER BY ... LIMIT`, so `k` results are `k` readable items.
5. Every provider refuses a non-finite number, a string with NUL or a lone surrogate, and a vector component beyond float32 range (`invalid_value`; a reader with such a string is `invalid_request`).
6. Filter equality is type-aware: a boolean matches only a boolean, numbers compare by value, and null matches an explicit null or a missing field.
7. Scores agree across providers to about 1e-5 relative (pgvector computes in float32), and ties break by `id`. A collection's items with a retired dimension are skipped by `query`, not an error.

### Keyword search

8. `search` obeys rules 1, 3 and 6. The reader rule and the filter are applied in the statement that ranks, so `k` results are `k` readable items when that many match.
9. An item matches when its text holds every word of the search. Words are runs of letters and digits, case folded, each counted up to 128 characters. There is no stemming, stop-word list, phrase or prefix search, and no segmentation of scripts written without spaces. Batten splits the words itself, so every provider agrees on what matches. A search has 1 to 64 distinct words.
10. A score may depend only on the item and the search. Statistics of the whole collection, such as how rare a word is, are not used: they would let a caller learn about items they may not read.
11. Scores order one result and nothing else. They are not comparable between providers, nor with `query` scores.
12. An item indexed without text, including every item indexed before its collection declared `text`, is not found by `search` until it is upserted again with text.

### Extractor port

An extractor turns a stored document into passages to index. `extract_passages(extractor, data, media_type, limits)` returns ordered `Passage {text, locator}` values. A locator is `{kind: page, start, end}` (from 1, both ends included) or `{kind: offset, start, end}` (characters of the decoded text, `end` excluded); one document uses one kind.

13. An `Extractor` names its `media_types` and implements `extract(data, media_type, limits)`. Batten ships one, `PlainText`, for UTF-8 `text/plain` and `text/markdown`. Other formats are supplied by the application or operator behind the same port.
14. Bytes, passages and characters per passage are bounded by `ExtractLimits`. A document over a limit is refused, never returned in part.
15. Extraction does not embed, store, schedule or grant anything. The caller chooses embeddings, item ids and `readers`.

### Approximate search (specified, not built)

Ranking stays exact by default. A later version may let a collection opt in with `approximate: true`; today that key is refused (`invalid_request`). The provider must then:

- keep rule 1 and rule 3: fewer than `k` results only when fewer than `k` readable items exist. An index scan returns neighbours first and filters readers afterwards. pgvector 0.8.6's iterative scan continues past filtered rows but stops after `hnsw.max_scan_tuples` (20,000 by default). With 39,900 unreadable items nearer than 100 readable ones, a query for 10 returned none, in both strict and relaxed order. A short result must therefore be repeated as an exact scan in the same transaction;
- state that results may miss a nearer item, since the exact repeat covers short results only;
- have the operator create the index, one for each collection, dimension and metric, because the runtime role cannot create indexes. pgvector's HNSW index on `vector` is limited to 2,000 dimensions.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Collection not declared | `unknown_collection` | No |
| Wrong dimensions, text for a collection that does not declare it, or a search with no words | `invalid_value` | No |
| Limit exceeded | `limit_exceeded` | No |
| Backend unavailable | `unavailable` | Yes |
| Malformed id, readers, `k` or declaration, `search` on a collection that does not declare `text`, or a `Collection` whose settings are not the declared ones | `invalid_request` | No |
| Replace or delete an item the caller cannot read, or scope not live | `permission_denied` | No |
| No binding for declared collections, or a bound backend without keyword search | `capability_unavailable` | No |
| Extraction: no support for the media type | `unsupported_media_type` | No |
| Extraction: the bytes cannot be read as that type | `unreadable` | No |

## Open Questions

1. Whether keyword search is the same interface or a second one. Resolved: the same collection and reader rule, as `search` on a collection that declares `text`.
2. How an item's access information is derived from its source record. Open: the caller supplies `readers`.
