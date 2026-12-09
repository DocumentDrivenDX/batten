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
**Version**: 0.1.0; capability `batten.search.vector/1`
**Related**: PRD FR-26; CONTRACT-003/004

## Purpose

Index text and records and search them by meaning or keywords, returning ranked matches the caller is allowed to see.

## Scope and Boundaries

Version 1 is an index per declared collection, upsert and delete of documents, and top-k queries with a filter. Embedding model hosting is `batten.model/1`'s concern. Cross-collection joins and reranking pipelines are outside version 1.

Built in `batten.vector`; see [the guide](../../guide/developer/vector-search.md). Two providers rank exactly: a SQLite file (`batten.vector.sqlite`) and pgvector on PostgreSQL 18 (`batten.postgres.vector`), built by the Databricks host from the stores binding and opt-in locally; neither has an approximate index, and the pgvector store's tests ran on a Databricks Lakebase (2026-12-09, `scripts/workspace_stores.py --job` and `scripts/workspace_apps.py --pytest`), but the deployed host has not served it. Differences from the first design: the host settings key is `vector_search` (its value holds `collections`); an `Item` is `{id, vector, readers, fields}` where `readers` lists the identities that may see the source record, or `*` for everyone; `query(vector, *, k, filter)` filters by equality on declared `filter_fields` and returns matches `{id, score, fields}` with a higher-is-better score for every metric (cosine similarity, dot product, or minus L2 distance); `upsert` and `delete` return counts.

## Normative Surface

`vector-search.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.search.vector, version: '1'}`. `collections` is a list of `{id, dimensions, metric, filter_fields}`. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.search.vector.collection(context, id)` returns a `Collection` with `upsert(items)`, `delete(ids)` and `query(vector, *, k, filter)`. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. Every item carries the access information the provider needs to hide it from people who may not see its source; a query never returns an item the caller cannot read.
2. Vectors must match the collection's dimensions.
3. `query` is bounded by `k` and a host cap; upsert and delete are bounded by a host batch cap.
4. The first shared provider is pgvector on PostgreSQL 18, which the local pgserver build already includes. It ranks exactly in SQL and applies the reader rule in the same statement as `ORDER BY ... LIMIT`, so `k` results are `k` readable items.
5. Every provider refuses a non-finite number, a string with NUL or a lone surrogate, and a vector component beyond float32 range (`invalid_value`; a reader with such a string is `invalid_request`).
6. Filter equality is type-aware: a boolean matches only a boolean, numbers compare by value, and null matches an explicit null or a missing field.
7. Scores agree across providers to about 1e-5 relative (pgvector computes in float32), and ties break by `id`. A collection's items with a retired dimension are skipped, not an error.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Collection not declared | `unknown_collection` | No |
| Wrong dimensions | `invalid_value` | No |
| Limit exceeded | `limit_exceeded` | No |
| Backend unavailable | `unavailable` | Yes |
| Malformed id, readers, `k` or declaration | `invalid_request` | No |
| Replace or delete an item the caller cannot read, or scope not live | `permission_denied` | No |
| No binding for declared collections | `capability_unavailable` | No |

## Open Questions

1. Whether keyword search is the same interface or a second one. Open: version 1 is vectors only.
2. How an item's access information is derived from its source record. Open: the caller supplies `readers`.
