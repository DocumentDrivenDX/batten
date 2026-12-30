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

**Databricks, in the App (SD-044).** When the stores binding lists `jobs` and the jobs file leaves out
`prefix`, no Databricks job exists. The App's process runs a scheduler, as the local host does,
over the PostgreSQL `jobs` component (`batten.postgres.jobs`), as the App's own service principal
(the `runAs` identity), in the locked environment the App already runs in: nothing installs, no
lock changes, no role is granted on the principal.

- **Its own host.** Jobs run on a second host in the same process with its own concurrency
  (`concurrency` in the jobs file, default 1) and the `max_seconds` ceiling, so a long job never
  takes one of the four request slots. CPU, memory and the 8 store connections are still shared.
- **Start.** The scheduler calls `recover` first: a run an earlier process left `running` and
  stopped beating becomes `failed` with code `interrupted` and is never run again. A run heartbeats
  every tick (15 s); one older than 60 s counts as stopped, so after a restart inside those 60 s
  the run stays `running` until a later tick calls `recover` again, and then it is reported.
- **A missed firing is not made up.** While the App is down nothing fires. With `catch_up: none`
  (the default) a firing missed beyond a 60 s grace is skipped and leaves no trace; Databricks
  raises no alert for it. `catch_up: latest` still fires the most recent missed firing once.
- **Failure notice.** `alert_to` in the jobs file is a list of roster identities (at most 16).
  When a run ends `failed`, `timed_out` or `interrupted`, the host sends one notice to each through
  the bound notify channel: the declared channel that has a template named `job-failed` (a deployment with two such channels is refused),
  with the values `$job`, `$run`, `$state` and `$code` (never the inputs). The application must
  declare and be granted `notify`, and the notify limits apply. With no `alert_to`, no such
  channel or a refused send nothing is sent and the failure is visible only in `history` and the
  audit. A run interrupted by a stop is reported at the next start.
- **Stop.** On shutdown the scheduler stops claiming and waits 5 s for running work; what is still
  running stays `running` and is interrupted by the next start.
- **Not covered.** `batten-databricks job` and `job-definitions` refuse such a deployment. Whether
  the platform ever stops, restarts or moves a running App, and what a two-instance deployment does,
  has not been observed on a workspace.

Jobs file additions: `concurrency` (integer, at least 1), `alert_to`; `prefix` is not written.
A jobs file without `prefix` selects this provider, and preparation then refuses a stores binding
that does not list `jobs`; with `prefix`, the Databricks Jobs backend below remains until the
removal slice.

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

**Jobs of a release with hooks.** `batten-databricks job` has no operator bindings, so it refuses a
release that declares hooks, and most that declare capabilities. Prepare the release for an
[embedded host](hosting.md#on-databricks) and start its jobs from an entry point in your own wheel:

```python
import os

from batten.hosting.databricks.embedded import DatabricksBindings, job_main


def bindings() -> DatabricksBindings:
    os.environ["BATTEN_LEDGER_KEY"] = read_from_your_secret_scope()
    return DatabricksBindings(hooks={"import": import_hook}, jobs_api=..., jobs_task=..., ...)


def main() -> None:  # [project.scripts] my-job = "my_app.job:main"
    job_main(bindings)
```

- Print the definitions with `batten-databricks job-definitions ... --entry-point my-app:my-job`
  (the wheel's name, then the script's). List your wheel in the task template's libraries or
  environment. Serverless compute promises no machine type: the platform's page *Configure the
  serverless environment* says a job "can run on either aarch64 or x86_64, and the architecture can
  change between runs". Both Databricks locks list the Linux aarch64 and Linux x86_64 wheels of
  every locked distribution ([ADR-024](../../02-design/adr/ADR-024-the-apps-host-admits-one-application-wheel.md),
  [ADR-025](../../02-design/adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)), so
  the locked install and the start check accept either. That was shown in linux/arm64 and
  linux/amd64 Python 3.11 containers on 2026-12-25; no workspace job has yet installed the lock on
  an aarch64 attempt. No retry setting is needed to choose the machine type.
  Choose retries for the job itself. The platform's page *Configure and edit tasks* ("Set a retry
  policy") says: "For most configurations, the default setting does not retry any tasks on task
  failure. Serverless jobs auto-optimize retries by default." Auto-optimization "automatically
  optimizes the compute used to run your jobs and retries failed tasks" and can be turned off per
  task with `"disable_auto_optimization": true`; `"max_retries": 0` sets no retries of your own. A
  job whose hook is not safe to run twice sets both. On the dev workspace on 2026-12-25 the
  machine type followed these settings: with the defaults, a first attempt ran on aarch64 and the
  platform's own repeat on x86-64; with both fields set every run had one attempt, on x86-64. A
  saved job created with `max_retries: 0` alone read back with no retry setting from `jobs get`.
  `job-definitions` does not print the job's `environments`; add the environment with the
  `dependencies` of your install to the printed JSON before you create the job.
- `bindings` takes nothing and is called after the `--setting` values are in the environment and the
  workspace has said that the process is the bound service principal. The same function can serve
  your App.
- A release that declares jobs needs `jobs_api` and `jobs_task` in its bindings here too, as in the
  App; a run without them is refused. With them a job function may start another declared job, as in
  [a hook](#use-it-from-a-hook). An id that is not a declared job is refused with `unknown_job`. The
  second run is started by the application's batch actor and runs as it. Derive its `run_key` from
  the first run's (`call.key`), so that a retry starts it once. In Databricks the service principal
  needs `CAN_MANAGE_RUN` on the job it starts.
- The rules of the stock command hold: one declared function, as the application's batch actor and
  never as a person, recorded before each effect and within the job's time limit. An embedded
  deployment must have the durable audit record.

**Jobs over UMF tables.** A release that serves UMF tables takes jobs when it declares its own
operations and marks the ones a job may run. See
[Jobs over UMF tables](hosting.md#jobs-over-umf-tables).

**What the job's compute needs.** Serverless compute sets no environment variables, so
`job-definitions` writes the approved values into the task's parameters as
`--setting NAME=VALUE`: the environment SHA-256, the PostgreSQL resource, the audit directory
(`/tmp/batten-audit`) and, for a deployment pinned to a Lakebase endpoint, its connection with
the service principal as the login. Add or replace one with `--setting` on `job-definitions`.
Lakebase's certificate verifies against the `certifi` bundle batten ships, so serverless needs no
setting for it; `--setting BATTEN_LAKEBASE_CA_FILE=PATH` is for an operator's own certificate
authority.
The release's authors are not a setting: they are in the environment document, so a job's
parameters carry none, and a job started with `BATTEN_MANIFEST_AUTHORS` in its environment refuses
to start.
Anyone who can see a job can read its parameters, so a name that holds a secret is refused. A
deployment that uses `BATTEN_DATABASE_URL` or the permission ledger's key therefore needs compute
that sets those variables, not serverless, or an entry point of its own that reads them.

A prepared application needs its app engine, which is the operator's code, so the ready-made
`batten-databricks job` command refuses it. Give the job an entry point of your own wheel that calls
`embedded.job_main` with `DatabricksBindings(engine=...)`. The `pgserver-pg18` wheel must be in the job
environment's `dependencies`, given by its path.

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
- A prepared application keeps its own limits: 10 seconds for one answer of its engine and 20 for one SQL statement.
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
  job from your own entry point (see "Jobs of a release with hooks" above).

Only a Python hook can ask. TypeScript hooks are withdrawn (SD-037).

## Limits

- **The Databricks entry point ran with a stand-in worker, before the start check of the whole
  environment.** On 2026-12-15, before the start check compared every installed distribution with
  the lock (2026-12-23), a declared job and a declared schedule ran on serverless compute as their
  service principal, and Databricks fired the schedule itself. The service-principal identity
  carries an empty email; whether an app engine accepts that is its own rule. With the
  start check as it is now, no job has passed it on serverless compute.
- **The start check refuses serverless.** On 2026-12-25 a declared job of an embedded release
  started from the application's own entry point on serverless environment version 2 (x86-64) and
  stopped at the host's start check with `dependency_unapproved`. The platform pre-installs more
  than 100 packages that the `databricks-apps` lock does not list (128 in one run), has its own pip,
  installs some packages twice, puts its own paths on `sys.path` and does not start the process with
  `python -P`. These runs were not as the application's service principal: the operator needs
  `servicePrincipal.user` on it to create the job with `run_as`, and did not have it.
- **Hooks on Databricks need operator bindings and the permission ledger** (see SD-002). A job with
  hooks starts from the application's own entry point, which has not run past the start check on a
  workspace.
- **Owner confirmation of a schedule** (`confirmation_required`) is not built.
- **Databricks schedules do not recheck access at firing**; they run as the job's own
  `run_as` principal. Pause the schedule to stop it.
- **SQLite is a single-machine store.** It is safe across processes on one machine, not
  across hosts.
