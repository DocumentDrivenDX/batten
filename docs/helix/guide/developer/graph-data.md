# Graph data

`batten.graph` implements `batten.data.graph/1`
([CONTRACT-018](../../02-design/contracts/CONTRACT-018-graph-data.md)): an application's
entities and relationships as a property graph. Version 1 is nodes and edges, atomic changes,
exact edge reads, history and a committed change feed. There is no query language.

## Declare

```python
settings = {"graph_data": {"graph": "work", "node_types": ["person", "task"],
                           "edge_types": ["assigned"], "history": True,
                           "properties": {"person": {"name": "string"},
                                          "task": {"title": "string", "points": "integer"},
                                          "assigned": {"since": "string"}}}}
```

`properties` is optional: per node or edge type, its property names and scalar types
(`string`, `integer`, `boolean`). When it is present every store refuses a property a type
does not declare, or one of another type (`invalid_value`); `None` removes a property. The
Truss provider needs it, because Truss keeps typed fields.

## Use

```python
from batten.graph import PutEdge, PutNode, graph

g = graph(context)
await g.apply(
    [PutNode("sam", "person", {"name": "Sam"}, expect=0),
     PutNode("t1", "task", {"title": "Ship"}, expect=0),
     PutEdge("e1", "assigned", "t1", "sam")],
    receipt_key="seed-1",
)
node = await g.get_node("t1")
edges = await g.neighbors("sam", direction="in", edge_type="assigned")
```

- `apply` commits every change or none. `expect` is a version precondition: `None` no check,
  `0` must not exist, `n` must be at version `n`. A failed precondition, a missing edge
  endpoint, or deleting a node that still has edges is `precondition_failed`; re-read and retry.
- `receipt_key` makes `apply` idempotent: a repeat returns the first receipt and changes
  nothing. Reusing a key with different changes is `precondition_failed`.
- A node or edge keeps the type it was created with; naming another is `precondition_failed`.
- Types must be declared (`unknown_type`). Properties are a JSON object whose keys are
  lower-case with `_` or `-` and whose values are scalars or lists of scalars, at most 64 KiB
  (`invalid_value`).
- `neighbors` returns the edges touching a node, in id order, by direction and edge type.
- With `history`, `history("node:<id>")` returns committed revisions newest first and
  `feed(after)` returns committed changes in whole commits, oldest first, so a consumer
  resumes from the last revision it saw.
- Every call runs for the calling actor and is audited as `graph:<verb>` with its outcome,
  never the property values.

## Bind (host)

```python
from batten.capabilities import GraphBindingConfig, HostCapabilities
from batten.graph.sqlite import SqliteGraphStore

HostCapabilities(gate, capture, settings, graph=GraphBindingConfig(SqliteGraphStore(path)))
```

`LocalApplication.graph` carries the binding in the local host. Any object that satisfies
`batten.graph.Backend` can be bound.

## Truss on PostgreSQL

`batten.truss.graph` stores the graph in [Truss](https://github.com/DocumentDrivenDX/truss)
(`umf-truss`), in the `truss` schema of the application's PostgreSQL database. Truss is an
optional dependency, imported when first used, and runs its catalog preparation with Bun,
which must be on the host's path. Each node type becomes a UMF record keyed `id` and each edge
type an association relationship over all node types, so the declared `properties` are the
catalog's fields.

```python
from batten.graph import parse_graph
from batten.truss.graph import TrussGraphBackend, provision_graph

spec = parse_graph(settings["graph_data"])
# Once per database, by an operator: install Truss, accept the catalog, grant the login.
provision_graph(spec, admin=connect_as_admin, login=connect_as_login, login_role="app_login")
backend = TrussGraphBackend(spec, connect_as_login)
```

On a deployed Databricks host the release declares `graph_data`, the operator supplies
`DatabricksBindings(graph=graph_binding(deployment, dsn))` (`batten.hosting.databricks._graph`),
and the permission ledger gates it like the other capabilities.

Differences a caller can see from the SQLite store:

- A `revision` is the position just after a commit in Truss's feed, not a counter: it grows
  but is not dense. A change that alters nothing (an identical put) commits nothing, keeps
  its version, and its receipt carries the newest revision of what it named.
- `history` returns `put` for a create or an update, `delete` for a delete, and carries
  `type`, and for an edge `source` and `target`. The history of a deleted node or edge is
  empty: Truss reads history by key.
- `neighbors` merges one Truss listing per edge type, so it is exact but does one read each.
- Writes in one process are serialized; a writer in another process is refused by Truss at
  once and surfaces as `unavailable` (retry).

## Limits

- Two providers: a SQLite file for one machine, and Truss on PostgreSQL.
- Property types are `string`, `integer` and `boolean`; lists, decimals and timestamps are not
  mapped to Truss yet.
- Truss on PostgreSQL has run only against a local PostgreSQL 18; Lakebase is unprobed, in
  particular creating Truss's roles there. One installation per database; upgrading one is
  Truss's own operation. Batten may not depend on `umf-truss` until a published release
  resolves with Batten's pins (ADR-017), so the dependency is not declared yet.
- A graph and a relational table do not share a transaction.
