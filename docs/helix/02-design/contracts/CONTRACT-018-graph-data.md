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
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.data.graph/1`
**Related**: ROADMAP; the Truss README; CONTRACT-003/004

## Purpose

Store an application's entities and relationships as a property graph with typed values, exact edge reads, history and committed change feeds, where flat tables express relationships poorly.

## Scope and Boundaries

Version 1 is create, read and edit of nodes and edges with preconditions and idempotent receipts, history reads and committed feeds. Graph query languages, algorithms and cross-application graphs are outside version 1. The first provider is Truss on PostgreSQL 18; it exposes more than this interface does.

This is a first design. Names of client functions are proposed and nothing here is built.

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
| Backend unavailable | `unavailable` | Yes |

## Open Questions

1. How a graph and a relational table in one application share a transaction, if they can.
2. Which transport reaches Truss across the process boundary ADR-017 requires, and which Truss release line is first qualified.
