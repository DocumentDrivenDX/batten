---
ddx:
  id: CONTRACT-020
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
    - id: batten.jobs.schedules.settings
      version: "0.1.0"
      title: Scheduled jobs requirement settings
      path: docs/helix/02-design/schemas/scheduled-jobs.schema.json
      schemaFormat: json-schema
---

# CONTRACT-020: Scheduled jobs

**Contract ID**: CONTRACT-020
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.jobs.schedules/1`
**Related**: PRD FR-19/20; CONTRACT-003/004

## Purpose

Run a declared function on a clock, with time zones, idempotent firing and a run history.

## Scope and Boundaries

Version 1 is cron-style and fixed-interval schedules for declared functions. Event triggers, calendars with holidays and dependencies between jobs are outside version 1. A firing becomes one durable unit of work; executing it is `batten.jobs.runs/1`.

This is a first design. Names of client functions are proposed and nothing here is built.

## Normative Surface

`scheduled-jobs.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.jobs.schedules, version: '1'}`. `schedules` is a list of `{id, function, when, timezone, catch_up}`. `catch_up` is `none` or `latest`; there is no replay of every missed firing. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.jobs.schedules.schedule(context, id)` returns a `Schedule` with `pause`, `resume`, `next_firings(n)` and `history(limit)`. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. A firing is idempotent: concurrent ticks produce one run.
2. After downtime, `none` skips missed firings and `latest` fires once, never a storm.
3. The owner confirms a schedule against its displayed identity, scope and timing; a material change invalidates the confirmation.
4. Access is rechecked at firing; if it is lost the schedule suspends and the owner sees why.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Schedule not declared | `unknown_schedule` | No |
| Owner confirmation stale | `confirmation_required` | After confirm |
| Access lost | `suspended` | After restore |
| Queue full | `backpressure` | Yes |

## Open Questions

1. Where the durable queue lives (PostgreSQL first, like messaging).
2. Whether a Databricks provider schedules on the platform (PRD FR-21) or in the host.
