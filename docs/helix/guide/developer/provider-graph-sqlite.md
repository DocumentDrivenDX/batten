<!-- provider: batten.graph.sqlite -->
<!-- store: A SQLite file on one machine -->
<!-- evidence: Local tests; single machine only -->
<!-- helix:publish audience=developer page=provider-graph-sqlite kind=reference voice=onboarding budget=200 reviewed=2026-12-30/evaluator-providers-1/0655c6b649a3a699 -->
<!-- helix:source packages/batten/src/batten/graph/sqlite.py sha256:9ca9b18efffef8da -->
<!-- helix:source docs/helix/guide/developer/graph-data.md sha256:5ffc4676476b9f49 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-018-graph-data.md sha256:0c72c3c96f135680 -->

# batten.graph.sqlite

`SqliteGraphStore` is the file-backed provider of `batten.data.graph/1`. It stores an application's entities and relationships as a property graph with declared node and edge types, atomic writes with preconditions, history and a change feed.

## Configuration

`SqliteGraphStore(path)` takes the database file. The application declares the graph in `capability_settings` under
`graph_data`; property types are `string`, `integer` and `boolean`. In the local host,
`LocalApplication.graph` carries the binding. Any object that satisfies `batten.graph.Backend` can be bound.

## Minimal example

```python
from batten.capabilities import GraphBindingConfig, HostCapabilities
from batten.graph.sqlite import SqliteGraphStore

HostCapabilities(gate, capture, settings, graph=GraphBindingConfig(SqliteGraphStore(path)))
```

```python
g = graph(context)
receipt = await g.apply(
    [PutNode("person", "sam", {"name": "Sam"}, ABSENT)],
    request_id="seed-1",
)
```

Declare `graph_data` and its types first; see [Graph data](graph-data.md) for the full example.

## Local testing

This provider is the stand-in for [batten.truss.graph](provider-truss-graph.md). Tests are in `tests/graph`, and the
same behavior cases run against both providers.

## Known limits

- Single machine.
- There is no graph query language or algorithm API in version 1, by design.
- Lists, decimals and timestamps are not property types.
- A graph and a relational table do not share a transaction.
- Positions and continuations are opaque and differ from Truss's.
