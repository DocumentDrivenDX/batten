<!-- provider: batten.truss.graph -->
<!-- store: Truss, in the truss schema of the application's PostgreSQL database -->
<!-- evidence: Ran on local PostgreSQL 18 and, with an explicit setting, on Lakebase (2026-12-10) -->
<!-- helix:publish audience=developer page=provider-truss-graph kind=reference voice=onboarding budget=350 reviewed=2026-12-30/evaluator-providers-3/78bba1b7989a4f1a -->
<!-- helix:source packages/batten-local/src/batten/truss/graph.py sha256:755f477c233ec11d -->
<!-- helix:source docs/helix/guide/developer/graph-data.md sha256:5ffc4676476b9f49 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-018-graph-data.md sha256:0c72c3c96f135680 -->

# batten.truss.graph

`TrussGraphBackend` stores the graph in [Truss](https://github.com/DocumentDrivenDX/truss) (`umf-truss`). Each node type becomes a UMF
record keyed `id` and each edge type an association relationship between its declared types, so the graph declaration
is the Truss catalog.

## Configuration

- Install `novirhyza-batten-local[truss]`: `umf-truss==0.3.0` with `umf-weft==0.4.59`. Truss 0.3.0 admits only psycopg
  3.3.10 with libpq 180007. Truss is imported when first used.
- Bun must be on the host's path; Truss runs its catalog preparation with it. `TrussGraphBackend(spec, connect, *, bun='bun')`
  names the executable.
- An operator runs `provision_graph(spec, admin=..., login=..., login_role=...)` once per database. A second call is refused
  with `already_installed`.
- On Lakebase, pass `tolerate_lakebase_platform_grantees=True` to accept the platform's four grantee roles. It is off by
  default and never implied. The guide lists what you accept.

## Minimal example

```python
from batten.graph import parse_graph
from batten.truss.graph import TrussGraphBackend, provision_graph

spec = parse_graph(settings["graph_data"])
provision_graph(spec, admin=connect_as_admin, login=connect_as_login, login_role="app_login")
backend = TrussGraphBackend(spec, connect_as_login)
```

On a deployed Databricks host the operator supplies `DatabricksBindings(graph=graph_binding(deployment, dsn))`.

## Local testing

Run against a local PostgreSQL 18 (the native CI job runs these tests). The tests install Truss on a new database each
run, so there is no migration. [batten.graph.sqlite](provider-graph-sqlite.md) is the lighter stand-in for application
tests.

## Known limits

- One Truss installation per database. A store installed by `umf-truss` 0.2.0 or earlier is refused by 0.3.0; drop the
  `truss` schema and its roles in a development database and provision again.
- History of a deleted entity is empty; the feed has it. A feed `next` may move past commits that changed nothing in this graph.
- Writes in one process are serialized. A writer in another process is refused at once and surfaces as `unavailable`.
- With `umf-weft` 0.4.57 Truss refuses the graph interface and the store reports `unavailable`.
- Lakebase ran with umf-truss 0.0.58 as a non-owner role (`scripts/workspace_graph.py`). Your `login_role` must not be a member
  of the platform's reader, writer or superuser roles.
- Lists, decimals and timestamps are not mapped to Truss.
