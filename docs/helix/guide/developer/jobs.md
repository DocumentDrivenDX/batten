# Scheduled jobs and background runs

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
| Databricks | Databricks Jobs: it fires schedules, queues, runs and keeps history | `batten.jobs.databricks` |
| Tests | In memory | `batten.jobs.memory` |

## Declare

Declarations go in the capability settings. A `function` names an operation the host
admits.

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
check, audit and timeout as a request, so a run is bounded by the host's per-call timeout;
`timeout_ms` can lower it, never raise it. If the subject is revoked or loses the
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

**Databricks.** `DatabricksJobs(api, factories, prefix, jobs, schedules)` takes
`WorkspaceClient().jobs` and a `Factories` object:

```python
from databricks.sdk.service import jobs as sdk_jobs
from batten.jobs.databricks import DatabricksJobs, SdkFactories

def task_for(name, function):      # you own this: what runs the function, and on what compute
    return sdk_jobs.Task(task_key="run", python_wheel_task=...)

backend = DatabricksJobs(w.jobs, SdkFactories(sdk_jobs, task_for), "batten-myapp", jobs, schedules)
await backend.declare()            # at deploy time: create or reset one Databricks job each
```

Each job and schedule becomes a Databricks job named `<prefix>.job.<id>` or
`<prefix>.schedule.<id>`. Schedules use Databricks's Quartz cron with the declared zone;
`to_quartz` raises `unsupported_schedule` for a cron that restricts both day-of-month and
weekday, and for an interval that is not a whole number of minutes or hours aligned to the
day. `start` calls `run-now` with an `idempotency_token` derived from the job and run key.
Databricks reports `MAXIMUM_CONCURRENT_RUNS_REACHED` after the fact, so it appears as a
failed run with code `backpressure`, not as a refused `start`.

**Running a function in a Databricks job (App declares, host binds).** The standalone
Databricks host ships `batten-databricks job`, which runs one declared function inside a
Databricks job as a service principal. The application declares `jobs` and `schedules`
requirements; the host binds them (provider `batten.jobs.databricks`, settings `prefix` and
`runAs`) and names exactly one `service-principal:<id>` identity, with its roles, in the
environment. That identity is not a user: it is excluded from `access.use` and the HTTP
identity cannot resolve it. `scripts/prepare_databricks_app.py --jobs FILE` writes those
documents from a file holding `jobs`, `schedules`, `prefix` and `resource`; list the
service principal in the identities file as `service-principal:<id>`.
`batten-databricks job-definitions` prints the job definitions (python wheel task
`batten-databricks`) for `databricks jobs create --json`, and `DatabricksJobs.declare`
creates them. The run key and function arrive as
job parameters and the idempotency key is `sha256(function:run_key)[:32]`.

**What the job's compute needs.** Serverless compute sets no environment variables, so
`job-definitions` writes the approved values into the task's parameters as
`--setting NAME=VALUE`: the environment SHA-256, the PostgreSQL resource, the audit directory
(`/tmp/batten-audit`) and, for a deployment pinned to a Lakebase endpoint, its connection with
the service principal as the login. Add or replace one with `--setting` on `job-definitions`, for
example `--setting BATTEN_LAKEBASE_CA_FILE=/etc/ssl/certs/ca-certificates.crt` on serverless.
Anyone who can see a job can read its parameters, so a name that holds a secret is refused. A
deployment that uses `BATTEN_DATABASE_URL` or the permission ledger's key therefore needs compute
that sets those variables, not serverless.

The prepared worker also needs `node` on the path and the `pgserver-pg18` wheel. On serverless,
list both in the job environment's `dependencies`: the PyPI package `nodejs-wheel` supplies
`node`, and the `pgserver-pg18` wheel is given by its path.

**How long a run may take.** The declared `timeout_ms` limits the function. The Databricks job's
own limit is ten minutes longer, because it also counts the time the compute takes to start.

**Who a job runs as.** The printed definitions set `run_as` to the bound service principal.
Whoever creates the job needs `servicePrincipal.user` on it. If you create the jobs with
`DatabricksJobs.declare`, pass the same value yourself, because Databricks otherwise runs a job
as its creator:

```python
DatabricksJobs(..., job_settings={"run_as": {"service_principal_name": "<application id>"}})
```

`batten-databricks job` asks the workspace who it is signed in as and stops with exit code 2
unless that is the bound principal. It therefore needs `databricks-sdk` (the `lakebase` extra).
No job acts for a person: a batch actor has no person's token, so governed data, connections with
a person's token and `caller` model aliases refuse it.

## Asking about another person

A run acts as the application, so a job that works through items with owners has to ask whether
each owner is still admitted. Declare that the application asks, and ask from the job function's
hook:

```python
settings = {"jobs": [...], "people": {"operations": ["read"]}}

async def sweep(call, context, proceed):
    # The `Actor.subject` the application recorded. No answer is a `PeopleError`: let it fail
    # the run, and never read it as "not admitted".
    owner = await context.person("alex")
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
| `PeopleError` with code `unavailable` | The host could not answer |

Only a batch actor may ask: a person's call is `permission_denied`, also when their call runs the
same hook. A use the application did not declare is `not_declared`. With a permission ledger the
declaration is the request `people/read/roster` (risk class `data`), and revoking it stops the next
call. The audit has `people:read:roster` with the outcome, and never who was asked about or their
roles. The answer is not an actor and gives no access. Do not build an `Actor` from it: that would
act as the person.

**Local.** The answer comes from `people` without the revoked. An entry lists operations, not
roles, so it may have an optional `roles` list of names, which only this call reads. Without it
`roles` is empty and `roles_complete` is false. The job's own subject is an entry in `people` too,
so it counts as admitted.

**Databricks.** The answer comes from the roster in the pinned environment, for subjects of the form
`user:<email>`. Nothing is read from the workspace and no person's token is needed.

- **It is only as fresh as the pinned environment.** A person the workspace has deactivated is still
  admitted here until you approve an environment without them and start the job with it.
- **Roles granted by a workspace group are not included**, because groups are read with the person's
  own token. When the environment's `groupRoles` names a group, `roles_complete` is false for
  everyone.
- **The stock command cannot run a hook that asks.** A hook needs operator bindings, and
  `batten-databricks job` takes none, so it refuses the release.

TypeScript hooks cannot ask yet.

## Limits

- **The Databricks entry point ran with a stand-in worker.** On 2026-12-15 a declared job and a
  declared schedule ran on serverless compute as their service principal, and Databricks fired the
  schedule itself. The service-principal identity carries an empty email; whether the generated
  hosted worker accepts that is unverified.
- **Hooks on Databricks need operator bindings and the permission ledger** (see SD-002).
- **Owner confirmation of a schedule** (`confirmation_required`) is not built.
- **Databricks schedules do not recheck access at firing**; they run as the job's own
  `run_as` principal. Pause the schedule to stop it.
- **SQLite is a single-machine store.** It is safe across processes on one machine, not
  across hosts.
