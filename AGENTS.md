# Working in Batten

Batten is an application SDK: a UMF/Weft/PostgreSQL-backed local host, an ASGI
registry and an object store. Packages: `packages/batten` (contracts, runtime, capabilities,
tables, asgi), `packages/batten-storage`, `packages/batten-local` (local host and
`umf_postgres`); example app in `examples/approval-desk`. One version for all,
checked by `scripts/check_versions.py`; releases are `v*` tags (`release.yml`).

- Setup and checks: `uv sync --frozen --all-packages`, `bun install --frozen-lockfile`,
  `uv run python scripts/check.py` (boundaries, ruff, ty, oxlint, tsc, pytest).
- Integration and browser tests need native PostgreSQL via pgserver:
  `uv run python scripts/prepare_approval.py`, `uv run pytest -m integration`,
  `bun run test:native`. They run nightly in CI; run them locally only on macOS or
  Linux with PostgreSQL on a Unix socket, never TCP 5432.
- The one local database stand-in is `tests/lakebase/lakebase_fake.py` (PostgreSQL on a Unix socket behind
  a TLS proxy, with the platform's roles, the trusted `databricks_auth` extension and the Lakebase
  durability profile). Use `cluster()` in a test, or `python tests/lakebase/lakebase_fake.py up --state DIR`
  for a process (it writes `DIR/env`; `down --state DIR` stops it). Add roles an installation must not see
  on demand, as `project_owner()` does, not at start.
- Import boundaries (`scripts/boundary_model.py`, `scripts/public-api.json`): portable
  packages must not import native or platform modules. Keep new public names in
  `public-api.json`.
- The Databricks host locks (`databricks-apps`, `databricks-operator`) are resolved for Linux
  x86_64 and Linux aarch64, because serverless jobs run on either. A dependency with compiled
  parts must publish a wheel for both at the locked version: `scripts/host_locks.py check`, run by
  `scripts/check.py`, fails when a target cannot be resolved or a locked distribution has no wheel
  for one (`publishes no wheel for <target>`).
- Use fabricated data only; no credentials. MIT OR Apache-2.0.
- `README.md` has the quickstart that `scripts/smoke_install.py` executes in CI; keep
  its commands and that script in step.
- A draft pull request gets quick checks only (the site build and the Note/Task
  preflight, when their files change); `check` and the native suite are skipped. Mark
  it ready for review to get the full run. A new push cancels the older run of the
  same pull request.
- CI is the gate. Do not commit evidence, receipts, verification JSON or
  qualification packets. `ROADMAP.md` lists what is not built; do not describe it as
  supported.

## Comment and suppression contract

- Comments only for URL-backed external quirks, Rust `// SAFETY:` notes, `@covers`/ADR/CONTRACT/TD references where non-obvious, public API docs for externally consumed libraries, license headers, and build directives.
- Every suppression carries a reason.
- No history, bead IDs, review findings, or dividers.
- No commented-out code or unlinked TODOs.
