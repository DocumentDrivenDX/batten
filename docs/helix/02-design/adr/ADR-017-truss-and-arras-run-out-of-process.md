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

# ADR-017: Truss and Arras run out of process until their pins align

**Status**: Proposed

## Problem

Graph storage (`batten.data.graph/1`) and a real ontology backend (`batten.ontology/1`)
are provided by Truss and by Arras's Truss adapter. Truss pins its dependencies exactly.
Batten's local host needs newer versions of two of them.

| Dependency | Truss 0.0.54 (`umf-truss`, and 0.0.55 source) | Batten (`novirhyza-batten-local`) |
|---|---|---|
| Weft | `weft-sql==0.4.51` | `umf-weft>=0.4.57,<0.5` |
| psycopg | `psycopg[binary]==3.3.6` | `psycopg[binary]>=3.3.7,<4` |
| pgserver | `pgserver-pg18==18.6.1` | `pgserver-pg18>=18.6.1,<19` (compatible) |
| UMF access (optional) | `umf_access==0.1.0.dev5` | `umf-access>=0.1.0.dev8,<0.2` |
| Also required by Truss | `mini-racer==0.14.1`, `jsonschema==4.26.0`, `referencing==0.37.0` | none |

Checked on 2026-12-03 with `uv pip compile` against the public index and the pgserver
find-links page:

- `umf-truss[native]` with `psycopg>=3.3.7` has no solution. The psycopg pin is a hard conflict.
- `weft-sql` and `umf-weft` are different distributions that both install the import
  package `weft`. Both wheels contain `weft/__init__.py` and `weft/weft.abi3.so`, so
  they cannot share an environment. The resolver does not detect this; the second
  install silently replaces the first.
- Truss's own release notes say `umf-weft` 0.4.56 is not a drop-in for its frozen query
  and disclosure archives, and that adopting it needs a preserving archive migration and
  new qualification.

## Decision

1. **Batten keeps its pins.** It does not downgrade to `weft-sql==0.4.51` or
   `psycopg==3.3.6`. Its shipped UMF/Weft provider is qualified on the newer versions, and
   a downgrade would change a shipped component to accommodate an unshipped one.
2. **No Batten distribution depends on `umf-truss` or `arras[truss]`.** The
   `batten.ontology.arras` adapter stays duck-typed and imports no Arras module.
3. **Truss runs in its own process and environment.** A graph-data provider reaches it
   across a process boundary, so Truss keeps its own cohort. The transport is not chosen:
   candidates are Arras's HTTP surfaces (operator and GraphQL console, which already
   embed the Truss adapter) and a Truss-side service. Until one is chosen and shown to
   carry the CONTRACT-018 operations, `batten.data.graph/1` stays designed.
4. **Upstream ask, not a Batten change.** Truss moves to `umf-weft>=0.4.57` (with its
   archive migration) and a psycopg range. Revisit this decision when
   `uv pip compile` resolves `umf-truss` together with `novirhyza-batten-local`
   and the `weft` import is provided by one distribution.

## Why we chose this

### Over aligning Batten down to Truss's cohort

It regresses a shipped provider, and Truss itself calls the Weft jump non-drop-in, so
the cost lands on Batten with no guarantee the older pair keeps working with
`umf-access` dev8 and later.

### Over a Truss extra on `novirhyza-batten-local`

Any extra that pulls `umf-truss` makes the install unsatisfiable, or worse, satisfiable
with a half-overwritten `weft` package.

### Over waiting silently

The conflict is reproducible now, and the ontology adapter already works without
importing Arras, so only the real storage backends are blocked.

## Consequences

**Good**: Batten's dependency set stays unchanged; the blocked work is named with a
trigger for revisiting it.

**Trade-offs**: A graph or Truss-backed ontology deployment needs a second process and
environment, and a transport that does not exist yet.

**Drift signals to watch**: an `umf-truss` or `arras[truss]` entry in any Batten
`pyproject.toml`; both `weft-sql` and `umf-weft` in one lock file.

## Reproduce

```sh
printf 'umf-truss[native]==0.0.54\npsycopg[binary]>=3.3.7\n' > c.in
uv pip compile c.in --python-version 3.11 \
  --find-links https://github.com/DocumentDrivenDX/pgserver/releases/expanded_assets/pg18.6-pgv0.8.6-r2
```
