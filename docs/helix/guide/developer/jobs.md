# Scheduled jobs and background runs

Providers: [batten.jobs.sqlite](provider-jobs-sqlite.md) for the local host and [batten.jobs.databricks](provider-jobs-databricks.md) for Databricks. This page is the guide; the provider pages are the reference for their constructors and settings.

`batten.jobs` implements `batten.jobs.runs/1`
([CONTRACT-021](../../02-design/contracts/CONTRACT-021-background-runs.md)) and
`batten.jobs.schedules/1`
([CONTRACT-020](../../02-design/contracts/CONTRACT-020-scheduled-jobs.md)). A *job* is a
declared function an application starts; a *schedule* fires a function on a clock. Both
produce *runs*, which have a handle, a durable record and a state.

The core is portable. Where runs are stored and who fires schedules depends on the host:

| Host | Store and scheduler | Module |
|---|---|---|
| Local | A SQLite file (`data/jobs.sqlite3`) and a supervisor loop inside the host | `batten.jobs.sqlite`, `batten.hosting.local` |
| Databricks | Databricks Jobs fires schedules, queues, runs and keeps history; or a scheduler in the App over PostgreSQL ([details](jobs-databricks.md)) | `batten.jobs.databricks`, `batten.postgres.jobs` |
| Tests | In memory | `batten.jobs.memory` |

## Declare

Declarations go in the capability settings. A `function` is the id of an operation the
application declares, as written there, underscores included. Both hosts refuse at load a
function the application does not declare. An `id` is `[a-z][a-z0-9-]{0,62}`, because on
Databricks it forms the job's name.

```python
settings = {
    "jobs": [{"id": "import", "function": "run-import", "timeout_ms": 20000, "max_concurrency": 1}],
    "schedules": [
        {"id": "nightly", "function": "run-import", "when": "0 2 * * *",
         "timezone": "America/New_York", "catch_up": "none"},
    ],
}
```

`when` is a five-field cron expression (numbers, ranges, lists and steps; no names) or an
ISO 8601 repeating interval `R/<start with offset>/<duration>`, such as
`R/2026-01-01T00:00:00Z/PT15M`, no shorter than a minute. A cron that restricts both
day-of-month and weekday means "either", as in Vixie cron. Cron times are wall-clock in
`timezone`: a time that does not exist that day does not fire, and a repeated hour fires once.

`catch_up` is `none` (a firing missed during downtime is skipped; one within a minute of
the check still fires) or `latest` (the most recent missed firing fires once, never a storm).
A firing refused because the job is at `max_concurrency` is offered again at each check: under
`none` for 60 seconds, after which it counts as missed, and under `latest` until there is room.

## Use it from a hook

```python
from batten.jobs import job, schedule

async def submit_hook(call, context, proceed):
    outcome = await proceed()
    if outcome.status == "succeeded":
        await job(context, "import").start({"batch": call.inputs["batch"]}, run_key=outcome.invocation)
    return outcome
```

`start` is idempotent by `run_key` (1 to 128 of `A-Za-z0-9._:-`): the same key returns the
same run. Inputs must be JSON and at most 64 KiB. The Databricks backend refuses more than 8 KiB by
default (`max_input_bytes`), a conservative setting and not a documented Databricks limit.
`Run.status`, `Run.record` and `Run.cancel` read and act on it. `schedule(context, id)`
gives `pause`, `resume`, `next_firings(n)` and `history(limit)`.

Every call checks that the invocation's scope is live and is audited as
`jobs:start:<id>`, `jobs:read:<id>`, `jobs:cancel:<id>` or `schedules:<verb>:<id>`.
A refused call starts nothing.

Errors are `JobsError` with a `code`: `unknown_job`, `unknown_schedule`, `unknown_run`,
`permission_denied`, `backpressure`, `invalid_request`, `unsupported_schedule`,
`capability_unavailable`.

## What a run executes

A run does not run as the person who started it. It runs as the application, so an
event-started or scheduled run can never borrow a caller's authority
(CONTRACT-021 rule 2). `started_by` records who asked, for audit only.

**Local.** `LocalApplication` takes `job_subject`, naming an entry in `people` whose
`operations` are the application's own authority. The supervisor mints a short-lived
`batch` identity for that subject, opens a scope and invokes the function as one admitted
operation, with the run id as the idempotency key. That is the same admission, identity
check and audit as a request, with a time limit of its own ([below](#how-long-a-run-may-take)).
If the subject is revoked or loses the
operation, schedules suspend with `access_lost` and queued runs fail with
`service_identity_unavailable`. Give the subject its own `people` entry and do not hand it
out as a login.

```python
LocalApplication(..., capability_settings=settings, job_subject="worker",
                 job_interval_seconds=15.0)
```

`LocalRuntime.open()` fails runs a dead process left running (`interrupted`, never
re-run, because the function may not be idempotent) and starts the supervisor loop;
`aclose()` stops it and waits for runs in flight.

**Why a supervisor and not cron.** The supervisor owns the store, runs inside the host
that already has the tables, identities and audit open, and needs nothing installed on the
machine. Firing is idempotent per schedule and instant (the run key is
`schedule:<id>:<UTC instant>`), so a second process that calls `Supervisor.tick()` on the
same file, such as a cron-driven script, cannot double-fire or double-claim. No cron
command ships.

Databricks hosts run jobs in the App's own scheduler or in Databricks Jobs. [Run jobs on Databricks](jobs-databricks.md)
covers both, the entry point for a release with hooks, jobs over UMF tables, the compute and who a job runs as.
[batten.jobs.databricks](provider-jobs-databricks.md) is the reference for the provider.

## How long a run may take

A run gets the time an ordinary call gets, 30 seconds on Databricks, until two things are set:

1. The application declares more: `timeout_ms` on the job, or `timeout_seconds` on the operation
   (local applications only). When both are set, the smaller counts. A schedule has no limit of its
   own, so declare a job with the same function; on Databricks the smallest `timeout_ms` among a
   function's jobs counts for every run of it.
2. The operator allows it: `LocalSettings.max_job_seconds`, or `max_seconds` in the file given to
   `prepare_databricks_app.py --jobs` (`maxSeconds` in the host's jobs binding). It cannot be less
   than the ordinary limit, and it changes nothing for a call that a person makes.

Without the operator's ceiling a declaration can only shorten a run. With it, a job that declares
more than the ceiling is refused when the application is prepared or started, and the message names
the operation.

- A local run holds one of the host's `max_concurrency` places until it ends, and closing the host
  waits for it.
- The prepared worker keeps its own limits: 20 seconds for one evaluation and for one SQL statement.
- The Databricks job's own limit is ten minutes longer than `timeout_ms`, because it also counts the
  time the compute takes to start.

## Asking about another person

A run acts as the application, so a job that works through items with owners has to ask whether
each owner is still admitted. Declare that the application asks, and ask from the job function's
hook:

```python
settings = {"jobs": [...], "people": {"operations": ["read"]}}

async def sweep(call, context, proceed):
    # The `Actor.subject` the application recorded. No answer is a `PeopleError`: let it fail
    # the run, and never read it as "not admitted". Only `not_known` lasts: skip that person.
    try:
        owner = await context.person("alex")
    except PeopleError as error:
        if error.code != "not_known":
            raise
        return await proceed()
    if owner is None:
        ...                              # the roster does not admit them
    elif "reviewer" in owner.roles:
        ...
    elif not owner.roles_complete:
        ...                              # they may hold the role; the host cannot tell
```

| Answer | Meaning |
|---|---|
| `None` | The roster does not admit this subject |
| `Person(subject, roles, roles_complete)` | Admitted, with these roles. When `roles_complete` is false they may hold more |
| `PeopleError` with code `unavailable` | The host could not answer. It may the next time |
| `PeopleError` with code `not_known` | The host can never answer for this person: a workspace group may admit them. Skip them and leave their access alone |

Only a batch actor may ask: a person's call is `permission_denied`, also when their call runs the
same hook. A use the application did not declare is `not_declared`. With a permission ledger the
declaration is the request `people/read/roster` (risk class `data`), and revoking it stops the next
call. The audit has `people:read:roster` with the outcome, and never who was asked about or their
roles. The identity the run acts as (`job_subject`, or the service principal) is not a person, so
asking about it gives `None`. The answer is not an actor and gives no access. Do not build an
`Actor` from it: that would act as the person.

**Local.** The answer comes from `people` without the revoked. An entry lists operations, not
roles, so it may have an optional `roles` list, which only this call reads. Without it `roles` is empty and
`roles_complete` is false. Name every role the application has in `LocalApplication(roles=...)`: an
entry with any other role is refused when the host is built.

**Databricks.** The answer comes from the roster in the pinned environment, for subjects of the form
`user:<email>`. Nothing is read from the workspace and no person's token is needed.

- **It is only as fresh as the pinned environment.** A person the workspace has deactivated is still
  admitted here until you approve an environment without them and start the job with it.
- **Roles granted by a workspace group are not included**, because groups are read with the person's
  own token. When the environment's `groupRoles` names a group, `roles_complete` is false for
  everyone.
- **Where a group admits people** (`admit` in `groupRoles`), a job cannot know whether somebody off the
  roster is in the group, because only their own sign-in shows it. The answer is the error `not_known`,
  however often you ask. Access left with somebody who is no longer in the group has no effect, because
  they cannot sign in. `None` is then the answer only for a subject that is no login.
- **A job reaches it through `job_main`.** A hook needs operator bindings. The stock
  `batten-databricks job` command takes none and refuses a release that declares hooks, so start the
  job from your own entry point (see [Jobs of a release with hooks](jobs-databricks.md#jobs-of-a-release-with-hooks)).

Only a Python hook can ask. TypeScript hooks are withdrawn (SD-037).

## Limits

- **Owner confirmation of a schedule** (`confirmation_required`) is not built.
- **SQLite is a single-machine store.** It is safe across processes on one machine, not
  across hosts.
- **Databricks limits** are on [Run jobs on Databricks](jobs-databricks.md#limits-on-databricks).
