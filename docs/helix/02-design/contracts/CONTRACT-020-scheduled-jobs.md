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
**Type**: host capability; built in `batten.jobs` (see ADR-018)
**Version**: 0.1.0; capability `batten.jobs.schedules/1`
**Related**: PRD FR-19/20; CONTRACT-003/004

## Purpose

Run a declared function on a clock, with time zones, idempotent firing and a run history.

## Scope and Boundaries

Version 1 is cron-style and fixed-interval schedules for declared functions. Event triggers, calendars with holidays and dependencies between jobs are outside version 1. A firing becomes one durable unit of work; executing it is `batten.jobs.runs/1`.

Built as `batten.jobs` (guide: `guide/developer/jobs.md`). Differences from this design:

- `Schedule.next_firings`, `pause`, `resume` and `history` are coroutines.
- Rule 3 (owner confirmation, `confirmation_required`) is not built.
- Rule 4 holds locally: the supervisor suspends a schedule with `access_lost` when the
  host's service identity loses the function. Databricks runs a schedule as its own
  `run_as` principal and does not recheck. Batten's entry point refuses a run whose process is
  not the service principal the host binds (ADR-018).
- `when` is a five-field cron without names, or `R/<start with offset>/<duration>` of at
  least one minute. A platform scheduler may refuse a rule it cannot express
  (`unsupported_schedule`).
- Added errors: `unknown_run`, `invalid_request`, `unsupported_schedule`,
  `capability_unavailable`.

## Normative Surface

`scheduled-jobs.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.jobs.schedules, version: '1'}`. `schedules` is a list of `{id, function, when, timezone, catch_up}`. `catch_up` is `none` or `latest`; there is no replay of every missed firing. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

`function` is the id of an operation the application declares ([SD-045](../solution-designs/SD-045-a-job-function-is-a-declared-operation-id.md)).
Both hosts refuse at load a function the application does not declare. On the Databricks host,
a release that declares its own operations must also mark the operation `job: true`. The local
host invokes the function as that operation, as the job subject's batch identity. The Databricks
host passes it as a job parameter and invokes it as that operation inside the job; it is in no
Databricks job name, which is built from `id`. Its one shape rule is that it holds no
whitespace, because the permission request `jobs/run-as/<function>` carries it. The earlier
pattern `[a-z][a-z0-9-]{0,62}` had no recorded reason; `id` keeps it.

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

1. Resolved by ADR-018: locally a SQLite file beside the audit log, not the application's PostgreSQL.
2. Resolved by ADR-018: Databricks schedules and runs on Databricks Jobs.
