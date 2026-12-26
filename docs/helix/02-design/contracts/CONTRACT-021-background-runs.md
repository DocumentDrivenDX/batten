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
**Type**: host capability; built in `batten.jobs` (see ADR-018)
**Version**: 0.1.0; capability `batten.jobs.runs/1`
**Related**: PRD FR-18/22; CONTRACT-003/004

## Purpose

Run heavy or long work outside the request, and let the application trigger it, inspect it and read its record.

## Scope and Boundaries

Version 1 is a declared function started by the application or by a schedule, with bounded resources, a run handle and a durable run record. Distributed workflows, compensation and arbitrary shell are outside version 1. Workers receive admitted requests and revocable capabilities, never a host credential or raw database connection.

Built as `batten.jobs` (guide: `guide/developer/jobs.md`). Differences from this design:

- `Run.status`, `record` and `cancel` are coroutines; `Job.runs(limit)` lists history.
- A run executes one declared operation as the application's batch service identity
  (rule 2). It has the time of an ordinary call unless the operator sets a ceiling for jobs
  (`max_job_seconds` locally, `maxSeconds` in the Databricks jobs binding). Under that ceiling a
  run may take what its operation or its `timeout_ms` declares, whichever is smaller. A
  declaration above the ceiling is refused at load, with the operation named.
- A running run is cancelled by flag: the supervisor stops it on its next tick, so
  `cancel` on a running run returns `running` until then.
- `max_concurrency` refuses a new run with `backpressure` locally; on Databricks the
  overflow appears afterward as a failed run with code `backpressure`.
- A run left `running` by a dead process is failed as `interrupted` and never re-run.
- Added errors: `unknown_run`, `invalid_request`, `capability_unavailable`.
- A run can ask whether a person is still admitted: `context.person(subject)`, built in
  `batten.capabilities` and declared as `people` (interface `batten.identity/1`). Rule 5.

## Normative Surface

`background-runs.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.jobs.runs, version: '1'}`. `jobs` is a list of `{id, function, timeout_ms?, max_concurrency?}`. Limits can lower, never raise, the operator's caps. The host binds each declared item under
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

`batten.jobs.runs.job(context, id)` returns a `Job` with `start(inputs, *, run_key)` returning a `Run`, and `Run.status`, `cancel` and `record`. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. `start` is idempotent by `run_key`.
2. Event-started runs use the application's own declared authority and cannot impersonate an interactive caller.
3. A denied call starts no worker.
4. Run records are durable and readable only by those authorized for the job.
5. Only a batch actor may ask about a person, only when the application declares it, and each ask
   is audited without the subject or the answer. "Not admitted", "admitted, with these roles, which
   may be incomplete" and "no answer" are three different results. The last one is an error and
   is never reported as "not admitted". An answer gives no authority.
   "No answer" has two codes: `unavailable` may pass, and `not_known` lasts, because a workspace
   group may admit the person and only their own sign-in shows their groups (CONTRACT-001, admission
   by group). On a host where a group admits, that is the answer for every login off the roster.
   The identity a run acts as is not a person: every host answers "not admitted" for it.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Job not declared | `unknown_job` | No |
| Foreign or impersonating caller | `permission_denied` | No |
| Timeout | `run_timeout` | Caller decides |
| Capacity | `backpressure` | Yes |

## Open Questions

1. Resolved: there is no separate worker module; the supervisor and executor are part of the host binding.
2. Run record retention. Open: the local store keeps every run, and Databricks applies its own retention.
