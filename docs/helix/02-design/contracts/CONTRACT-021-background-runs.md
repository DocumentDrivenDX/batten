---
ddx:
  id: CONTRACT-021
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.jobs.runs.settings
      version: "0.1.0"
      title: Background runs requirement settings
      path: docs/helix/02-design/schemas/background-runs.schema.json
      schemaFormat: json-schema
---

# CONTRACT-021: Background runs

**Contract ID**: CONTRACT-021
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.jobs.runs/1`
**Related**: PRD FR-18/22; CONTRACT-003/004

## Purpose

Run heavy or long work outside the request, and let the application trigger it, inspect it and read its record.

## Scope and Boundaries

Version 1 is a declared function started by the application or by a schedule, with bounded resources, a run handle and a durable run record. Distributed workflows, compensation and arbitrary shell are outside version 1. Workers receive admitted requests and revocable capabilities, never a host credential or raw database connection.

This is a first design. Names of client functions are proposed and nothing here is built.

## Normative Surface

`background-runs.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.jobs.runs, version: '1'}`. `jobs` is a list of `{id, function, timeout_ms?, max_concurrency?}`. Limits can lower, never raise, the host's caps. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.jobs.runs.job(context, id)` returns a `Job` with `start(inputs, *, run_key)` returning a `Run`, and `Run.status`, `cancel` and `record`. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. `start` is idempotent by `run_key`.
2. Event-started runs use the application's own declared authority and cannot impersonate an interactive caller.
3. A denied call starts no worker.
4. Run records are durable and readable only by those authorized for the job.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Job not declared | `unknown_job` | No |
| Foreign or impersonating caller | `permission_denied` | No |
| Timeout | `run_timeout` | Caller decides |
| Capacity | `backpressure` | Yes |

## Open Questions

1. Whether workers are a module (`workers`) this capability requires, or part of its provider.
2. Run record retention.
