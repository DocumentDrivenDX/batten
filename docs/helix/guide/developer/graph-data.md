# Graph data

`batten.graph` implements `batten.data.graph/1`
([CONTRACT-018](../../02-design/contracts/CONTRACT-018-graph-data.md)): an application's
entities and relationships as a property graph. Version 1 is nodes and edges, atomic changes,
exact edge reads, history and a committed change feed. There is no query language.

## Declare

```python
settings = {"graph_data": {"graph": "work", "node_types": ["person", "task"],
                           "edge_types": ["assigned"], "history": True}}
```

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

On the deployed Databricks host the release declares `graph_data` and its stores binding lists
`graph` in `components`; the host builds `PostgresGraphStore` (`batten.postgres.graph`) on the
stores connection source, in the stores schema and keyed by the application and the declared
graph name. A release that declares `graph_data` without that component is refused before it
serves. `stores-migrate` creates the tables. The PostgreSQL store has not run on a Databricks
workspace.

## Limits

- Providers are a SQLite file for one machine and the PostgreSQL store for the Databricks host. There is no Truss provider.
- Commits to one graph take one row lock, so writers queue; a write that waits past the lock timeout is `unavailable`, and the caller retries with the same `receipt_key` (the store returns the committed receipt or applies once, also after a lost response to a commit).
- Order and resume by `revision`, never by `Revision.at`: `at` is the time the caller asserted.
- The graph is per application, not per person: anyone granted `graph/resource/<graph>` reads every node.
- Sharing a database with the application's tables does not share a transaction. Treat the graph as derived state and derive each `receipt_key` from the relational record's id and version, so repeating a write is safe.
- Values are not checked against UMF types.
- A graph and a relational table do not share a transaction (see above).
