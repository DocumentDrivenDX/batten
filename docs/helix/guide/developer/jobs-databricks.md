# Run jobs on Databricks

Providers: [batten.jobs.databricks](provider-jobs-databricks.md), the reference for the constructor and its settings.
[Scheduled jobs](jobs.md) covers the contract and the local host. This page covers the three ways a Databricks
host runs jobs, what the compute needs and which limits apply.

## Databricks, in the App (SD-044)

When the stores binding lists `jobs` and the jobs file leaves out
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
that does not list `jobs`; with `prefix`, the Databricks Jobs backend (next section) is used.

## Databricks Jobs

`DatabricksJobs(api, factories, prefix, jobs, schedules)` takes
`WorkspaceClient().jobs` and a `Factories` object:

```python
from databricks.sdk.service import jobs as sdk_jobs
from batten.jobs.databricks import DatabricksJobs, SdkFactories

def task_for(name, function):      # you own this: what runs the function, and on what compute
    return sdk_jobs.Task(task_key="run", python_wheel_task=...)

backend = DatabricksJobs(w.jobs, SdkFactories(sdk_jobs, task_for), "batten-myapp", jobs, schedules)
await backend.declare()            # at deploy time: create or reset one Databricks job each
```

The provider's naming, schedule translation and backpressure behaviour are on [its provider page](provider-jobs-databricks.md#known-limits).

## Running a function in a Databricks job (App declares, host binds)

The standalone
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

## Jobs of a release with hooks

`batten-databricks job` has no operator bindings, so it refuses a
release that declares hooks, and most that declare capabilities. Prepare the release for an
[embedded host](hosting-databricks.md#on-databricks) and start its jobs from an entry point in your own wheel:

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
  [a hook](jobs.md#use-it-from-a-hook). An id that is not a declared job is refused with `unknown_job`. The
  second run is started by the application's batch actor and runs as it. Derive its `run_key` from
  the first run's (`call.key`), so that a retry starts it once. In Databricks the service principal
  needs `CAN_MANAGE_RUN` on the job it starts.
- The rules of the stock command hold: one declared function, as the application's batch actor and
  never as a person, recorded before each effect and within the job's time limit. An embedded
  deployment must have the durable audit record.

## Jobs over UMF tables

A release that serves UMF tables takes jobs when it declares its own
operations and marks the ones a job may run. See
[Jobs over UMF tables](hosting-lakebase-own.md#jobs-over-umf-tables).

## What the job's compute needs

Serverless compute sets no environment variables, so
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

The prepared worker also needs `node` on the path and the `pgserver-pg18` wheel. On serverless,
list both in the job environment's `dependencies`: the PyPI package `nodejs-wheel` supplies
`node`, and the `pgserver-pg18` wheel is given by its path.

## Who a job runs as

The printed definitions set `run_as` to the bound service principal.
Whoever creates the job needs `servicePrincipal.user` on it. If you create the jobs with
`DatabricksJobs.declare`, pass `job_settings` with that `run_as` yourself, because Databricks otherwise runs a job
as its creator ([provider page](provider-jobs-databricks.md#configuration)).

`batten-databricks job` asks the workspace who it is signed in as and stops with exit code 2
unless that is the bound principal. It therefore needs `databricks-sdk` (the `lakebase` extra).
No job acts for a person: a batch actor has no person's token, so governed data, connections with
a person's token and `caller` model aliases refuse it.

## Limits on Databricks

- **The Databricks entry point ran with a stand-in worker, before the start check of the whole
  environment.** On 2026-12-15, before the start check compared every installed distribution with
  the lock (2026-12-23), a declared job and a declared schedule ran on serverless compute as their
  service principal, and Databricks fired the schedule itself. The service-principal identity
  carries an empty email; whether the generated hosted worker accepts that is unverified. With the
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
- **Databricks schedules do not recheck access at firing**; they run as the job's own
  `run_as` principal. Pause the schedule to stop it.
