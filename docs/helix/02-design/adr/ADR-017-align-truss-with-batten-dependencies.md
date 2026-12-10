---
ddx:
  id: ADR-017
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-018
      kind: informed_by
    - id: CONTRACT-019
      kind: informed_by
---

# ADR-017: Align Truss's pins with Batten's instead of separating them

**Status**: Accepted

## Problem

Graph storage (`batten.data.graph/1`) and a real ontology backend (`batten.ontology/1`)
are provided by Truss and by Arras's Truss adapter. The published Truss 0.0.54
declares exact pins that conflict with Batten's.

| Dependency | Truss 0.0.54 (published) | Truss 0.0.56 (`main`, unreleased) | Batten |
|---|---|---|---|
| Weft | `weft-sql==0.4.51` | `umf-weft==0.4.57` | `umf-weft>=0.4.57,<0.5` |
| psycopg | `psycopg[binary]==3.3.6` | `psycopg[binary]==3.3.6` | `psycopg[binary]>=3.3.7,<4` |

`weft-sql` and `umf-weft` both install the import package `weft`, so they cannot share an
environment. 0.0.56 removes that conflict. The psycopg conflict remains.

## What was measured (2026-12-03)

Truss `origin/main` (c70470a8) installed from source with `--no-deps` into a Python 3.11
environment with `psycopg 3.3.7`, `umf-weft 0.4.57`, `pgserver-pg18 18.6.1` and
`umf-core 0.10.8`, running Truss's CI command `pytest -n 4 -m "not slow"`:

- Unchanged: 627 failed, 643 passed. Every failure is `PsycopgHost` raising
  "Selected psycopg/libpq/PostgreSQL tuple required", because `PsycopgProfile.psycopg`
  defaults to `'3.3.6'` and the host compares it with the installed version.
- With that one default changed to `'3.3.7'`: 1270 passed, 0 failed, 610 skipped. Six
  modules did not import because the optional `pg8000` extra was not installed.

Not measured: Truss's slow tests, its quickstart on 3.3.7, the second `3.3.6` site in
`_psycopg_epoch_cut.py`, the `group-profiles.json` definition text, and anything on
Python 3.13.

## Decision

1. **Truss relaxes its dependency on psycopg to the version Batten uses.** The change is
   in Truss: a psycopg 3.3.7 profile (or a profile list), the `native` extra, the epoch-cut
   check and the qualification fixtures. Batten does not downgrade.
2. **No Batten distribution depends on `umf-truss` or `arras[truss]` yet.** An extra is
   added when a published Truss resolves together with `novirhyza-batten-local`, shown
   by `uv pip compile`.
3. **`batten.data.graph/1` stays designed** until that release exists and a provider is
   built on it. The transport question is open only if the Truss API is not usable
   in-process.
4. The earlier proposal to run Truss out of process is withdrawn: it rested on declared
   pins, not on a measured incompatibility.

## Consequences

**Good**: one environment, no second process or transport.

**Trade-offs**: Truss's exact-tuple qualification means each psycopg bump is a Truss
change.

**Drift signals to watch**: `weft-sql` and `umf-weft` in one lock file.

## Reproduce

```sh
printf 'umf-truss[native,query]==0.0.56\npsycopg[binary]>=3.3.7\n' > c.in
uv pip compile c.in --python-version 3.11 \
  --find-links https://github.com/DocumentDrivenDX/pgserver/releases/expanded_assets/pg18.6-pgv0.8.6-r2
```

This fails today: 0.0.56 is unpublished, and 0.0.56 pins psycopg 3.3.6.

## Update, 2026-12

Truss relaxed its psycopg pin (DocumentDrivenDX/truss#65, merged). The latest published
release, 0.0.55, predates that change, so the reproduction above still fails until Truss
publishes a release that carries it. Batten takes no Truss dependency before then, and the
graph capability ships over SQLite only.

## Update (2026-12-10)

`umf-truss` 0.0.57 was published (the pin is 0.0.58 since 2026-12-10, same tuple for psycopg 3.3.7 and libpq 180006). Its base dependencies (`jsonschema`, `referencing`,
`mini-racer`) do not pin psycopg, and with `umf-weft==0.4.59` it resolves with
`psycopg[binary]>=3.3.7` by `uv pip compile`. Decision 2 is met: `novirhyza-batten-local`
declares a `truss` extra (`umf-truss==0.0.57`, `umf-weft==0.4.59`). Under `umf-weft`
0.4.57 Truss refuses the graph interface ("Weft binding with truss-host/0.2 graph.apply
required"), so the Weft floor for that extra is 0.4.59. The graph tests passed against
the pair on PostgreSQL 18 (pgserver, Unix socket).

## Update (2026-12-10, later)

`umf-truss` 0.0.58 admits PostgreSQL 18 servers from 18.6 on the host path Batten uses, and
Batten pins it. On Lakebase, Truss's install is refused with `third_party_grant` because
Lakebase's event triggers grant on every new object to `databricks_gateway`,
`databricks_superuser`, `databricks_reader_<oid>` and `databricks_writer_<oid>`. Truss has no
code change for it: its `tolerated_grantees` policy admits roles the operator names. Batten
exposes that as `provision_graph(tolerate_lakebase_platform_grantees=True)`, off by default,
accepting exactly those four roles (the oid read from the database, each verified to exist).
The accepted trade-off: the gateway and reader roles can read every Truss table, the writer role
can create objects in the `truss` schema, `databricks_superuser` holds grant option, and Truss
still refuses any other role **at install time**. Truss does not re-scan grants at runtime, so a
member of `databricks_superuser` can re-grant Truss privileges to a third party after install
without Truss detecting or refusing it; an operator's `login_role` must not itself be a member of
`databricks_reader_<oid>`, `databricks_writer_<oid>` or `databricks_superuser`, or the runtime
role inherits these privileges regardless of its own grants. `scripts/workspace_graph.py` ran the
install and the graph operations on Lakebase with it on 2026-12-10.
