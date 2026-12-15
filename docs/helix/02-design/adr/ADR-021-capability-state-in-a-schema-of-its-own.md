---
ddx:
  id: ADR-021
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: ADR-011
      kind: informed_by
    - id: ADR-018
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
---

# ADR-021: Capability state lives in a schema of its own in the application's database

**Status**: Accepted for the permission ledger; other components follow

## Problem

Capabilities need durable, shared state on a deployed host (the permission ledger first).
The application's own schema is UMF-managed with guard roles, and the same database is the
only one a Databricks app is known to have.

## Decision

- One package, `batten.postgres`, in `batten-local`: a connection source, a migration runner
  and one subroot per component (`batten.postgres.permissions`), each exporting a public
  `COMPONENT`. Portable packages never import it.
- One schema (default `batten_store`) owned by `<schema>_owner`; code runs as
  `<schema>_runtime`, which each login holds `WITH INHERIT FALSE, SET TRUE`. The roles protect
  against mistakes, not against anyone who can log in with the application's credentials.
- The host builds the family from the admitted deployment. The host document declares it as a
  `batten.postgres.stores` binding on the application's own database with
  `sharesApplicationData: true`; the operator approves the sharing by pinning the document.
- `ConnectionSource.run(work)` is the only transaction API: shielded from cancellation, retried
  only before COMMIT, an ambiguous COMMIT surfaced. Connections never prepare statements.
- `migrate` does roles, schema, grants and every component migration in one transaction under
  an advisory lock. Startup never migrates; it accepts a schema newer than the code only when
  the extra migrations are additive.
- Every connection asks for its password when it opens, for the pool, the approval app and
  provisioning, so a short-lived credential never has to outlive a process.
- PUBLIC may execute nothing in the schema that Batten created. PostgreSQL grants that right on
  every new function, and UMF refuses to install an application beside one. `migrate` revokes
  it on every run, which also repairs an older schema. Functions that belong to an extension
  are left alone.
- The audit record is one of the components (`audit`), because an App's disk does not outlive it.
  It is append-only: the runtime role may insert and read, and triggers refuse every change.
- One host process has one connection budget, split between calls on the application's data,
  this pool and the agent store's.
- Agent sessions are Tether's, in a second schema (`batten_agent`) that the same provisioning run
  makes and the runtime login is granted directly. The stores binding names it.
- The ledger is tamper-evident with a keyed MAC on every event and the head row, keyed from
  outside the database (`BATTEN_LEDGER_KEY`, a Databricks secret resource).

## Consequences

A deployed release can start with a durable ledger and no operator code. Provisioning needs a
separate identity (`--provision`, `stores-migrate`). Whether a real Lakebase database accepts
the role and grant steps is a probe to run, not an assumption.
