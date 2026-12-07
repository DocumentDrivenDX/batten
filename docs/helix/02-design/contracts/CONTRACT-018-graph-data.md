---
ddx:
  id: CONTRACT-018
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
    - id: batten.data.graph.settings
      version: "0.1.0"
      title: Graph data requirement settings
      path: docs/helix/02-design/schemas/graph-data.schema.json
      schemaFormat: json-schema
---

# CONTRACT-018: Graph data

**Contract ID**: CONTRACT-018
**Type**: host capability, built in `batten.graph`
**Version**: 0.1.0; capability `batten.data.graph/1`
**Related**: ROADMAP; the Truss README; CONTRACT-003/004

## Purpose

Store an application's entities and relationships as a property graph with typed values, exact edge reads, history and committed change feeds, where flat tables express relationships poorly.

## Scope and Boundaries

Version 1 is create, read and edit of nodes and edges with preconditions and idempotent receipts, history reads and committed feeds. Graph query languages, algorithms and cross-application graphs are outside version 1. Providers: a SQLite file store (the local default) and a PostgreSQL store (the Databricks host's, in the stores schema). Truss on PostgreSQL 18 is a possible later provider; it exposes more than this interface does.

Built in `batten.graph` with a SQLite store and a PostgreSQL store (`batten.postgres.graph`); see [the guide](../../guide/developer/graph-data.md). The PostgreSQL store has not run on a Databricks workspace. The Truss provider is not built. `Revision.at` is the time the caller asserted, not an ordering key: order and resume by `revision`. Differences from the first design: the host settings key is `graph_data` (its value is the settings object); `apply` takes changes `PutNode`, `PutEdge`, `DeleteNode`, `DeleteEdge` with an `expect` version precondition (None none, 0 absent, n at version n); `neighbors` returns edges; the client adds `get_node`, `get_edge` and `feed(after)`, a committed change feed in whole commits; a reused `receipt_key` with different changes is `precondition_failed`.

## Normative Surface

`graph-data.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.data.graph, version: '1'}`. `graph` names the graph the application owns; `node_types` and `edge_types` list the UMF types it uses; `history` asks for history reads. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.data.graph.graph(context)` returns a `Graph`. `Graph.get`, `neighbors`, `apply(changes, *, receipt_key)` and, when declared, `history`. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. Every call runs for the calling `Actor` and goes through the host's admission and audit.
2. `apply` is idempotent by `receipt_key`; a retry returns the original receipt.
3. Values are typed by UMF; a value that fails its type is refused whole.
4. It does not reuse `batten.data.relational/1` operations; an application may require both.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Type not declared | `unknown_type` | No |
| Precondition failed | `precondition_failed` | After re-read |
| Value fails its type | `invalid_value` | No |
| Backend unavailable | `unavailable` | Yes, with the same `receipt_key` |
| Malformed id, key, limit or change | `invalid_request` | No |
| History or feed without `history` declared | `capability_unavailable` | No |
| Scope no longer live | `permission_denied` | No |

## Open Questions

1. A graph and a relational table do not share a transaction, even in one PostgreSQL database: UMF writes application data in its own worker's transaction. Treat the graph as derived state and write to it with a `receipt_key` taken from the relational record's id and version; a repeated `apply` returns the first receipt or applies once, so a crash between the two writes is repaired by repeating it.
2. Which Truss release, if any, is later qualified on Batten's `umf-weft` and psycopg versions (ADR-017).
