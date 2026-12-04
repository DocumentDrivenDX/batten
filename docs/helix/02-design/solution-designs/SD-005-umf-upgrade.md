---
ddx:
  id: SD-005
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-020
      kind: informed_by
---

# SD-005: Moving from UMF 0.10.8 to 0.10.15

**Status**: Plan, with one probe run (below). The upgrade itself is not done. Facts come from
PyPI metadata, UMF's changelog and its source tree at tag `umf-v0.10.15`.

## Why

[ADR-020](../adr/ADR-020-workflows-use-umf-workflow-declarations.md) adopts `umf.workflow`,
which exists from UMF 0.10.13. The repository pins `umf-core` and `umf-codegen` 0.10.8,
`umf-access` 0.1.0.dev8 and `umf-weft` 0.4.57. The upgrade is also what the declarative bar
([SD-003](SD-003-declarative-coverage.md)) needs for typed `json` and `set` fields, GIN and
partial indexes, and host extensions in `umf.tables`.

## What is pinned today

| Where | Pin |
|---|---|
| Root `pyproject.toml`, `dev` group | `umf-core==0.10.8`, `umf-codegen==0.10.8`, `umf-access==0.1.0.dev8`, `umf-weft==0.4.57` |
| `packages/batten-local/pyproject.toml` | `umf-access>=0.1.0.dev8,<0.2`, `umf-codegen>=0.10.8,<0.11`, `umf-weft>=0.4.57,<0.5` |
| `lintel` extra | `umf-access[generated]==0.1.0.dev10`, `umf-codegen==0.10.10` |
| `uv.lock` | the four dev pins |
| `.github/workflows/ci.yml` | UMF source at commit `d67da43` builds `umf_access_generated_executor` and `umf_access` wheels; codegen 0.10.10 installed from the `umf-v0.10.10` release assets |

## What upstream did

- **One version line.** From 0.10.12, `umf-core`, `umf-codegen` and `umf-access` share a version
  and are on PyPI. `umf-access` 0.10.15 requires `umf-core>=0.10.15,<0.11`, `pydantic>=2.13`
  (this repository has 2.14.2) and Python 3.11 to 3.14. Its `generated` extra pins
  `umf-access-generated-executor==0.1.0a11`.
- **`umf-weft` is separate.** 0.4.57 is still the latest, so no change.
- **The executor is not on PyPI.** `umf-access-generated-executor` 0.1.0a11 exists only in the
  UMF source tree. CI already builds it from source, so that step stays but moves from a pinned
  commit to the `umf-v0.10.15` tag.
- **Python surfaces Batten imports remain in the tree at 0.10.15:** `umf_access.unified`
  (`AsyncSession`, `SessionIdentity`, `GeneratedNativeError`, `prepared_writes`),
  `umf_access.generated`, `umf_access.lifecycle`, `umf_access_generated_executor`. Whether their
  signatures changed is not yet known: that is what the first step finds out.
- **Not a compatibility release.** UMF calls `umf_access` a local prerelease with target
  qualification pending, so names can still move between versions.

## Probe result

Step 1 of the plan was run on macOS in a throwaway environment outside the repository: the
locked dependencies, then `umf-core`, `umf-codegen` and `umf-access` 0.10.15, the executor built
from the `umf-v0.10.15` source tarball, and the existing Lintel build copied across. No file in
the repository was changed.

| Check | Result |
|---|---|
| `ty check` | passes |
| `ruff check` | passes |
| unit tests (`-m "not integration"`), including `tests/runtime` | pass, 413 and 107 |
| `-m integration` (native PostgreSQL through pgserver) | 12 passed |

So the existing import surface and generated-table behavior work unchanged on 0.10.15, and the
migration is the pin and CI change in steps 2 to 4, with no source port. What the probe did not
cover:

- The integration tests run the approval desk in a separate environment that
  `scripts/prepare_approval.py` builds from the lockfile, so that part still ran 0.10.8. It will
  only move with the lockfile.
- Lintel was the existing build at CI's pinned commit, not a rebuild against 0.10.15, and the
  `lintel` extra's own pins (`umf-access[generated]==0.1.0.dev10`) were not resolved.
- Browser scenarios (`bun run test:native`) and the README quickstart were not run.
- Nothing was deployed.

## Plan

1. **Probe, in a scratch environment.** Done; see above.
2. **Move the pins.** Root dev pins to 0.10.15 (core, codegen, access); `batten-local` ranges to
   `umf-access>=0.10.15,<0.11` and `umf-codegen>=0.10.15,<0.11`; `lintel` extra to
   `umf-access[generated]==0.10.15` and `umf-codegen==0.10.15`. Regenerate `uv.lock`. The
   `lintel` extra's own `lintel-api` pin must accept the new access line; check this before
   editing.
3. **Fix the import surface, if CI finds anything.** The probe found nothing to port in
   `batten.umf_postgres`. If a CI run on the real pins disagrees, port to the new names and add
   no shims for names that are gone.
4. **Move CI.** Point the checkout at the `umf-v0.10.15` tag (a commit SHA from that tag, as the
   other pinned actions do), build the executor wheel from it, and install codegen 0.10.15 from
   PyPI instead of release assets. Update `scripts/prepare_databricks_app.py`, which writes a
   `umf` version into the app bundle, if its range needs to follow.
5. **Run what only CI runs.** Integration and browser tests need native PostgreSQL and run
   nightly; run them on a Linux machine or let the nightly job do it before merge, since the
   access runtime is exactly what they exercise.
6. **Then, separately,** adopt `umf.workflow` per ADR-020. That is a design and feature change,
   not part of this one.

## Risks

- `umf_access` is pre-qualification, so a second break between 0.10.15 and the next release is
  likely. Pin exactly and upgrade on purpose.
- The generated-table and migration APIs (`apply_table_migration`, `GeneratedConnectionRoute`)
  sit under the PostgreSQL provider's schema management; a change there affects deployed
  schemas, not only tests. Treat a migration-semantics change as a stop, not a port.
- The Databricks app bundle carries a UMF version of its own; a mismatch between what
  `prepare_databricks_app.py` writes and the pins would only show on a deployed app.

## Out of scope

Adopting `umf.workflow`, `json` and `set` fields, GIN or partial indexes, or host extensions.
This change only moves the version and keeps behavior the same.

## Decisions needed

1. Does the upgrade go in this pull request, or a separate one? This one holds the services
   inventory and has a stated rule to stay unmerged; I recommend a separate branch from `main`,
   since the upgrade is unrelated to the inventory.
