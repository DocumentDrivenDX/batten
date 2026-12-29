---
ddx:
  id: ADR-018
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-020
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
---

# ADR-018: Jobs use the platform scheduler where there is one, and a supervisor locally

**Status**: Proposed

## Problem

`batten.jobs.schedules/1` and `batten.jobs.runs/1` need something that fires schedules,
holds a queue, runs work and keeps history. CONTRACT-020 left two questions open: where
the durable queue lives (PostgreSQL first), and whether Databricks schedules on the
platform or in the host.

## Decision

1. **One portable client, two kinds of backend.** The client (`start`, `status`, `cancel`,
   `pause`, `next_firings`, `history`) is the same. A `Backend` is either a `Store` that a
   Batten `Supervisor` drives, or a platform scheduler.
2. **Databricks schedules and runs on Databricks Jobs.** Batten does not run its own clock
   on Databricks Apps: an app's compute can stop, and Jobs already provide schedules,
   queueing, retries, history and a run-as principal. Each declared job and schedule is one
   Databricks job; `start` uses `run-now` with an idempotency token.
3. **Locally, a supervisor inside the host over a SQLite file.** The supervisor ticks every
   few seconds, fires due schedules, claims queued runs and executes them as the application's
   batch service identity through the same host path as a request. SQLite, not the
   application's PostgreSQL: that schema is UMF-managed with guard roles, and a job queue
   there would need its own migration and grants. SQLite is stdlib, transactional, and
   shared safely between processes on one machine. This answers CONTRACT-020's first open
   question differently from its "PostgreSQL first" suggestion. The Databricks host's store
   is the PostgreSQL `jobs` component of ADR-021 (`batten.postgres.jobs`), which implements
   the same port.
4. **Not OS cron.** Cron needs installing and removing entries on the user's machine, has
   no notion of the host's identities or audit, and cannot recover or cancel runs. Because
   firing is idempotent per schedule and instant, a cron-driven `tick` remains possible
   against the same file; it is not built.
5. **At-most-once.** A run left `running` by a dead process is failed as `interrupted`,
   never re-executed: the function may not be idempotent. Callers that want retries start a
   new run with a new key.

## Why we chose this

### Over a Batten clock on Databricks

It would stop when the app's compute stops, duplicate Jobs, and give schedules a second
source of truth in the workspace.

### Over one scheduler for every host

Quartz cron cannot say everything five-field cron can, and a platform scheduler's history
is the platform's. Keeping the client the same and the backend replaceable avoids
lowering Batten's own semantics to the weakest platform.

### Over running everything in the request path

Work longer than the host's per-call timeout, and work that must happen with nobody
signed in, cannot.

## Consequences

**Good**: the local host needs nothing installed; Databricks uses its own scheduler.

**Trade-offs**:
- Semantics differ slightly by backend: Databricks reports concurrency overflow after the
  fact; it cannot express a cron restricting both day-of-month and weekday; it does not
  recheck access at firing.
- A run has the time of an ordinary call unless the operator sets a ceiling for jobs
  (CONTRACT-021).
- The Databricks entry point exists (`batten-databricks job`) and extends admission: the
  application declares `jobs`/`schedules`, the host binds them with one service principal.
  It asks the workspace who it is signed in as and refuses, before it opens the database or
  records anything, unless that is the bound service principal. A person who runs the command
  or owns the job is refused, so the record never names a principal that did not act. The
  printed job definitions set `run_as` to that principal. It ran as one on the dev workspace
  on 2026-12-15, started by hand and by the schedule.
- The stock entry point has no operator bindings, so it refuses a release with hooks. An
  application that embeds the host starts such a job from its own entry point (`job_main`), which
  hands over its bindings and goes through the same checks.
- The printed definitions carry the approved, non-secret settings as task parameters, because
  serverless compute has no environment variables. A secret is refused there. A job's task
  parameters carry no authors: they are in the environment document, and the job refuses
  `BATTEN_MANIFEST_AUTHORS`.

**Drift signals to watch**: a second store implementation whose tests differ from the
shared suite; a backend that re-executes `interrupted` runs.
