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
      version: "0.2.0"
      title: Graph data requirement settings
      path: docs/helix/02-design/schemas/graph-data.schema.json
      schemaFormat: json-schema
---

# CONTRACT-018: Graph data

**Contract ID**: CONTRACT-018
**Type**: host capability, built in `batten.graph`
**Version**: 0.2.0 (breaking against 0.1.0); capability `batten.data.graph/1`
**Related**: ROADMAP; Truss CONTRACT-016 (graph interface); CONTRACT-003/004; ADR-017

## Purpose

Store an application's entities and relationships as a property graph with declared, typed properties, exact edge reads, history and committed change feeds, where flat tables express relationships poorly.

## Scope and Boundaries

The contract exposes the Truss model: a node is a record of a declared type and an edge an association between nodes of declared types, both addressed by (type, id) and carrying declared scalar properties; a write is a group of changes with `any`, `absent` or `version n` preconditions under a request id; history is decoded revisions; the feed is whole committed transactions read after an opaque position. Graph query languages, algorithms and cross-application graphs are outside version 1.

Two providers meet it: Truss on PostgreSQL 18 (`batten.truss.graph`, over Truss's graph interface, needing Truss 0.0.58 with `umf-weft` 0.4.59, the `truss` extra; run against a local PostgreSQL and, with `tolerate_lakebase_platform_grantees`, against Lakebase) and a SQLite file for one machine (`batten.graph.sqlite`). Where a provider cannot match Truss exactly the difference is stated below, never hidden. See [the guide](../../guide/developer/graph-data.md).

**Changes from 0.1.0** (all breaking): ids are per type, so entities are addressed by (type, id) and no call takes a bare id; `apply(changes, *, request_id)` returns a `Receipt` of per-change results (`created`, `changed`, `unchanged`, `deleted`, with versions) and a `revision` that identifies the committed group, instead of a revision counter; `expect` is `ANY`, `ABSENT` or `at_version(n)`; node and edge types declare their properties and an edge type its source and target node types; `neighbors` takes a `Ref` and pages with a continuation; `history` takes (type, id), returns decoded revisions (`create`, `update`, `delete`) and pages; `feed(after)` takes an opaque position (or `None`) and returns whole transactions and a `next` position; an identical put changes nothing and keeps its version.

## Normative Surface

`graph-data.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface `{id: batten.data.graph, version: '1'}`:

```json
{"graph": "work",
 "node_types": {"person": {"name": "string"}, "task": {"title": "string", "points": "integer"}},
 "edge_types": {"assigned": {"source": ["task"], "target": ["person"], "properties": {"since": "string"}}},
 "history": true}
```

`graph` names the graph the application owns. A node type maps its property names to scalar types (`string`, `integer`, `boolean`); `id` is reserved. An edge type names the node types it may join (`source`, `target`) and its own properties. A type name is a node type or an edge type, not both. `history` asks for history and feed reads. Every property is optional; a property not given on a put is absent after it. The host binds each declared item under `binding.settings` through CONTRACT-004; the application never names a backend, address or credential.

### Client

`batten.graph.graph(context)` returns a `Graph`; context is host-authenticated, and a client cannot supply an actor.

| Call | Meaning |
|---|---|
| `get_node(type, id)`, `get_edge(type, id)` | The entity with its version, or `None` |
| `apply(changes, *, request_id)` | Commit every change or none; returns a `Receipt` |
| `neighbors(node: Ref, direction, edge_type, limit, after)` | An `EdgePage`: edges touching the node, ordered by edge type then id (byte order), `continuation` when more remain |
| `history(type, id, limit, after)` | A `HistoryPage`: revisions newest first, decoded, with `continuation`; needs `history` |
| `feed(after, limit)` | A `FeedPage`: whole transactions after a position, oldest first, and `next`; needs `history` |

Changes are `PutNode(type, id, properties, expect)`, `PutEdge(type, id, source, target, properties, expect)`, `DeleteNode(type, id, expect)` and `DeleteEdge(type, id, expect)`; `source` and `target` are `Ref(type, id)`. `expect` is `ANY` (no check), `ABSENT` (the entity must not exist) or `at_version(n)` (it must exist at version n). Later changes in a group see earlier ones. A put replaces: properties not given become absent, and a put equal to the stored entity is `unchanged` (nothing written, version kept). Deleting a node that has edges is refused. A `Revision` carries the entity's `ref`, `version`, `operation` (`create`, `update`, `delete`), the properties after the change (before it, for a delete), the actor and time, and for an edge its `source` and `target`. A `Transaction` is one committed group's changes, never split, with a `position`.

### Rules

1. Every call runs for the calling `Actor` and goes through the host's admission and audit.
2. `apply` is idempotent by `request_id`: the same changes return the original receipt (`replayed`) and write nothing; different changes under the same id are `precondition_failed` (`request_conflict`). A group that fails leaves its id unused.
3. Properties are checked against the declaration before the store sees them: an undeclared property or one of the wrong type is `invalid_value`; an edge between types its declaration does not allow is `precondition_failed` (`endpoint`).
4. Versions only increase while an entity lives; a delete is a change. Do not rely on the number a delete reports.
5. A receipt's `revision` identifies the committed group (Truss's writer transaction id) and is empty when every change was `unchanged`. It is not a feed position: `feed(after=receipt.revision)` is not supported. Positions and continuations are opaque: use only what a page returned. A feed `next` may advance past commits that changed nothing in this graph.
6. History of an entity that was deleted may be empty (Truss reads history by key); the feed is the complete record.
7. It does not reuse `batten.data.relational/1` operations; an application may require both.

### Providers

**Truss.** Each node type is a Truss record keyed `id`; each edge type an association relationship from its source types to its target types. `apply` is one Truss group with the request id as Truss's, `neighbors` is `edges.neighborhood`, `history` is `history.revisions` and `feed` is `feed.read_after`; positions and continuations are Truss's own. Truss refusals map to `precondition_failed` (version, key_exists, not_found, has_edges, endpoint, request_conflict, multiplicity), `invalid_value` and `unavailable` (busy, catalog changed, transport). Truss admits one writer per installation at a time. It needs Bun on the host's path, runs in the `truss` schema beside Batten's store schema (one installation per database), and `provision_graph` installs it and accepts the catalog built from the declaration; on Lakebase it created Truss's owner and registrar roles, `GraphRoles`, and a password login role (2026-12-10), but a Databricks App service principal as the runtime role is unprobed.

**SQLite.** The same contract in one file for one machine. Positions are `s<n>` strings and continuations are its own, but callers must treat them as opaque.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Type not declared | `unknown_type` | No |
| Precondition failed (`detail`: `version`, `key_exists`, `not_found`, `has_edges`, `endpoint`, `request_conflict`) | `precondition_failed` | After re-read |
| Value fails its type | `invalid_value` | No |
| Backend unavailable | `unavailable` | Yes |
| Malformed id, key, limit or change | `invalid_request` | No |
| History or feed without `history` declared | `capability_unavailable` | No |
| Scope no longer live | `permission_denied` | No |

## Open Questions

1. How a graph and a relational table in one application share a transaction, if they can.
2. Which Truss release is first qualified on Batten's `umf-weft` and psycopg versions (ADR-017). Truss 0.0.58 with `umf-weft` 0.4.59 is the pair run so far (0.0.57 before it); the native CI job runs its tests.
3. On Lakebase (PostgreSQL 18.7) Truss's install is refused with `third_party_grant` for four platform roles; `provision_graph(tolerate_lakebase_platform_grantees=True)` accepts exactly them, with the trade-off in the graph guide. Provisioning, the graph operations and the Databricks binding as a non-owner role ran there on 2026-12-10 (`scripts/workspace_graph.py`). A deployed host serving a graph, and an App service principal as the runtime role, have not.
4. Truss reads history by key, so a deleted entity's history is empty until Truss can read it by identity; proposed to the Truss session.
