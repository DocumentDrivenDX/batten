# Graph data

Providers: [`batten.graph.sqlite`](provider-graph-sqlite.md), [`batten.truss.graph`](provider-truss-graph.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

`batten.graph` implements `batten.data.graph/1`
([CONTRACT-018](../../02-design/contracts/CONTRACT-018-graph-data.md)): an application's
entities and relationships as a property graph, shaped like [Truss](https://github.com/DocumentDrivenDX/truss)'s
graph model. Nodes and edges are declared types with declared properties, addressed by
(type, id); writes are atomic groups with preconditions and a request id; history and the
change feed are decoded revisions and whole committed transactions. There is no query language.

## Declare

```python
settings = {"graph_data": {
    "graph": "work",
    "node_types": {"person": {"name": "string"},
                   "task": {"title": "string", "points": "integer"}},
    "edge_types": {"assigned": {"source": ["task"], "target": ["person"],
                                "properties": {"since": "string"}}},
    "history": True,
}}
```

Property types are `string`, `integer` and `boolean`. An edge type names the node types it may
join. Every property is optional.

## Use

```python
from batten.graph import ABSENT, PutEdge, PutNode, Ref, at_version, graph

g = graph(context)
sam, t1 = Ref("person", "sam"), Ref("task", "t1")
receipt = await g.apply(
    [PutNode("person", "sam", {"name": "Sam"}, ABSENT),
     PutNode("task", "t1", {"title": "Ship"}, ABSENT),
     PutEdge("assigned", "e1", t1, sam)],
    request_id="seed-1",
)
node = await g.get_node("task", "t1")
page = await g.neighbors(sam, direction="in", edge_type="assigned")
more = await g.neighbors(sam, after=page.continuation) if page.continuation else None
```

- `apply` commits every change or none and returns a `Receipt` with one `Result` per change
  (`created`, `changed`, `unchanged` or `deleted`, and the version). `expect` is `ANY`,
  `ABSENT` or `at_version(n)`. A failed precondition, a missing edge endpoint, or deleting a
  node that still has edges is `precondition_failed` with a `detail`; re-read and retry.
- A put replaces the entity: properties not given are absent afterwards. A put equal to what
  is stored is `unchanged` and keeps the version.
- `request_id` makes `apply` idempotent: the same changes return the first receipt
  (`replayed`) and write nothing; different changes under the same id are
  `precondition_failed` (`request_conflict`).
- Types and properties must be declared (`unknown_type`, `invalid_value`).
- `neighbors` returns an `EdgePage`: edges touching a node ordered by edge type then id, with a
  `continuation` to pass as `after`.
- With `history`, `history(type, id)` returns decoded revisions newest first (`create`,
  `update`, `delete`, with properties, actor and time, and `source` and `target` for an edge)
  and `feed(after, limit)` returns whole committed transactions oldest first with a `next`
  position. Start a feed with `None` and resume from `next`; positions and continuations are
  opaque, so use only what a page returned.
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

`batten.truss.graph` stores the graph in Truss (`umf-truss`), in the `truss` schema of the
application's PostgreSQL database. Truss is an optional dependency (`novirhyza-batten-local[truss]`: `umf-truss==0.3.0` with `umf-weft==0.4.59`; Truss 0.3.0 admits only psycopg 3.3.10 with libpq 180007), imported when first used,
and runs its catalog preparation with Bun, which must be on the host's path. Each node type
becomes a UMF record keyed `id` and each edge type an association relationship between its
declared types, so the declaration is the catalog.

A Truss store installed by `umf-truss` 0.2.0 or earlier is refused by 0.3.0 (its baseline digest changed). Batten ships no persistent Truss store, so there is no migration: drop the `truss` schema and its roles in a development database and run `provision_graph` again, which reloads the store from the graph declaration. The tests do this on every run, each on a new database.

```python
from batten.graph import parse_graph
from batten.truss.graph import TrussGraphBackend, provision_graph

spec = parse_graph(settings["graph_data"])
# Once per database, by an operator: install Truss, accept the catalog, grant the login.
provision_graph(spec, admin=connect_as_admin, login=connect_as_login, login_role="app_login")
backend = TrussGraphBackend(spec, connect_as_login)
```

**Lakebase.** Lakebase's platform event triggers grant on every new schema, table and
sequence to four roles, so Truss refuses the install (`third_party_grant`). Pass
`tolerate_lakebase_platform_grantees=True` to `provision_graph` to accept exactly those:
`databricks_gateway`, `databricks_superuser`, `databricks_reader_<oid>` and
`databricks_writer_<oid>`, the oid being the connected database's, read in the install
transaction; each must exist, or the call is refused and Truss is not asked. It is off by
default, never implied, and is not applied to a local PostgreSQL unless you pass it. What you
accept: `databricks_gateway` and `databricks_reader_<oid>` can read every Truss table,
`databricks_writer_<oid>` can create objects in the `truss` schema, and `databricks_superuser`
holds those privileges with grant option, so a member of it can re-grant them to a third party
after install; Truss does not re-check this at runtime. Truss still refuses any other role at
install time. Your `login_role` must not itself be a member of `databricks_reader_<oid>`,
`databricks_writer_<oid>` or `databricks_superuser`, or it inherits these privileges regardless
of its own grants. The call returns a `GraphInstall` naming the roles tolerated and why, logged
as `batten.truss`, and Truss keeps its own evidence of them in the installation.

On a deployed Databricks host the release declares `graph_data`, the operator supplies
`DatabricksBindings(graph=graph_binding(deployment, dsn))` (`batten.hosting.databricks._graph`),
and the permission ledger gates it like the other capabilities.

Where Truss differs from SQLite, as a caller sees it:

- Positions and continuations are Truss's; SQLite's are its own. Neither may be built by hand.
- A feed `next` may move past commits that changed nothing in this graph.
- History of a deleted entity is empty: Truss reads history by key. The feed has it.
- Writes in one process are serialized; a writer in another process is refused by Truss at
  once and surfaces as `unavailable` (retry).
- The number a delete reports as its version is not part of the contract.

## Limits

- Two providers: a SQLite file for one machine, and Truss on PostgreSQL.
- Property types are `string`, `integer` and `boolean`; lists, decimals and timestamps are not
  mapped to Truss yet.
- Truss on PostgreSQL ran against a local PostgreSQL 18, and on Lakebase (PostgreSQL 18.7) on 2026-12-10 (`scripts/workspace_graph.py`, umf-truss 0.0.58, as a non-owner role; see the provider notes in `docs/services.json`). On Lakebase the install needs `tolerate_lakebase_platform_grantees` (above). One installation per database; upgrading one is
  Truss's own operation. The `truss` extra needs `umf-weft` 0.4.59; with 0.4.57 Truss refuses
  the graph interface and the store reports `unavailable`. The native CI job runs these tests.
- A graph and a relational table do not share a transaction.
- `provision_graph` is a one-time step: a second call is refused with `already_installed` and changes nothing.
