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

Version 1 is create, read and edit of nodes and edges with preconditions and idempotent receipts, history reads and committed feeds. Graph query languages, algorithms and cross-application graphs are outside version 1. The first provider is Truss on PostgreSQL 18; it exposes more than this interface does.

Built in `batten.graph` with a SQLite store and, in `batten.truss.graph`, a Truss store over Truss's graph interface (Truss CONTRACT-016); see [the guide](../../guide/developer/graph-data.md). The Truss store has run against a local PostgreSQL 18 only, and needs a Truss release that carries that interface (0.0.57, not yet published). Differences from the first design: the host settings key is `graph_data` (its value is the settings object); `apply` takes changes `PutNode`, `PutEdge`, `DeleteNode`, `DeleteEdge` with an `expect` version precondition (None none, 0 absent, n at version n); `neighbors` returns edges; the client adds `get_node`, `get_edge` and `feed(after)`, a committed change feed in whole commits; a reused `receipt_key` with different changes is `precondition_failed`.

## Normative Surface

`graph-data.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.data.graph, version: '1'}`. `graph` names the graph the application owns; `node_types` and `edge_types` list the types it uses; `history` asks for history reads; `properties` declares, per type, its property names and scalar types (`string`, `integer`, `boolean`). With `properties` every store refuses an undeclared or mistyped property (`invalid_value`), and a store that keeps typed fields needs it. A type's id is one namespace per graph, and a node or edge keeps the type it was created with. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.data.graph.graph(context)` returns a `Graph`. `Graph.get`, `neighbors`, `apply(changes, *, receipt_key)` and, when declared, `history`. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. Every call runs for the calling `Actor` and goes through the host's admission and audit.
2. `apply` is idempotent by `receipt_key`; a retry returns the original receipt.
3. Values are typed by UMF; a value that fails its type is refused whole.
4. It does not reuse `batten.data.relational/1` operations; an application may require both.

### Revisions

`Revision` carries `type` and, for an edge, `source` and `target` when the store keeps them. A `revision` number orders commits within one store and is the position to resume `feed` from; it is dense in SQLite and only increasing in Truss. A change that alters nothing is a no-op on Truss and returns the newest revision of what it named.

### Truss mapping

Each node type is a Truss record keyed `{"id": ...}`; each edge type an association relationship over every node type, so an edge names its endpoint types. `apply` is one Truss group with `any`, `absent` or `version n` preconditions and the receipt key as request id; `neighbors` is `edges.neighborhood`; `history` is `history.revisions`; `feed(after)` is `feed.read_after`. Truss refusals map to `precondition_failed` (version, key, missing, edges, endpoint, request conflict), `invalid_value` (a value its catalog refuses) and `unavailable` (busy, catalog changed, transport).

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Type not declared | `unknown_type` | No |
| Precondition failed | `precondition_failed` | After re-read |
| Value fails its type | `invalid_value` | No |
| Backend unavailable | `unavailable` | Yes |
| Malformed id, key, limit or change | `invalid_request` | No |
| History or feed without `history` declared | `capability_unavailable` | No |
| Scope no longer live | `permission_denied` | No |

## Open Questions

1. How a graph and a relational table in one application share a transaction, if they can.
2. Which Truss release is first qualified on Batten's `umf-weft` and psycopg versions (ADR-017). Until one is published the Truss store has no declared dependency and its tests skip where `umf-truss` is not installed.
3. Creating Truss's roles and schema on Lakebase is unprobed.
