<!-- provider: batten.jobs.databricks -->
<!-- store: Databricks Jobs, which fires schedules, queues runs and keeps history -->
<!-- evidence: Ran on the dev workspace on serverless compute with a stand-in worker; the start check refuses serverless today -->
<!-- helix:publish audience=developer page=provider-jobs-databricks kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-1/c33329679d0d2765 -->
<!-- helix:source packages/batten/src/batten/jobs/databricks.py sha256:149b6a2ffa14da21 -->
<!-- helix:source docs/helix/guide/developer/jobs.md sha256:a2d2960d0fc4fe1a -->
<!-- helix:source docs/helix/guide/developer/jobs-databricks.md sha256:14b4d3610dff3cd8 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-020-scheduled-jobs.md sha256:3a26fd1c46d20ac5 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-021-background-runs.md sha256:f8385d388da39e54 -->

# batten.jobs.databricks

`DatabricksJobs` is the Databricks provider of `batten.jobs.schedules/1` and `batten.jobs.runs/1`. Each declared job and schedule becomes a Databricks job named `<prefix>.job.<id>` or `<prefix>.schedule.<id>`.

## Configuration

`DatabricksJobs(api, factories, prefix, jobs, schedules=(), *, max_input_bytes=8192, job_settings=None)`.

- `api` is `WorkspaceClient().jobs`.
- `factories` is an `SdkFactories(sdk_jobs, task_for)` or `JsonFactories(task_for)`. You own `task_for(name, function)`, which says what runs the function and on what compute.
- The host binds the provider with settings `prefix` and `runAs`, and names exactly one `service-principal:<id>` identity in the environment.
- Set `job_settings={"run_as": {"service_principal_name": "<application id>"}}` when you create jobs with `declare`. Otherwise Databricks runs a job as its creator.

## Minimal example

```python
from databricks.sdk.service import jobs as sdk_jobs
from batten.jobs import parse_jobs, parse_schedules
from batten.jobs.databricks import DatabricksJobs, SdkFactories

def task_for(name, function):
    return sdk_jobs.Task(task_key="run", python_wheel_task=...)   # your task definition

jobs, schedules = parse_jobs(settings["jobs"]), parse_schedules(settings["schedules"])
backend = DatabricksJobs(w.jobs, SdkFactories(sdk_jobs, task_for), "batten-myapp", jobs, schedules)
await backend.declare()
```

`batten-databricks job-definitions` prints the job definitions for `databricks jobs create --json`.

## Local testing

`JsonFactories` builds job definitions without the SDK, so tests can pass a fake `api` and check the definitions. `batten.jobs.memory` and [batten.jobs.sqlite](provider-jobs-sqlite.md) are the local stand-ins. Tests are in `tests/jobs`.

## Known limits

- A cron that restricts both day of month and weekday, or an interval off the minute or hour grid, raises `unsupported_schedule`.
- Databricks reports `MAXIMUM_CONCURRENT_RUNS_REACHED` after the fact, so it appears as a failed run with code `backpressure`.
- A `*/5 * * * *` schedule fired on the dev workspace (2026-12-09), and pause and resume work. The platform minimum interval was not probed.
- The start check refuses serverless, and a job with hooks has not run past it on a workspace. [Run jobs on Databricks](jobs-databricks.md#limits-on-databricks) records both.
- No job acts for a person. Governed data and `caller` model aliases refuse a batch actor.

A jobs file that leaves out `prefix` selects an in-App scheduler over `batten.postgres.jobs` instead. See [Run jobs on Databricks](jobs-databricks.md) for that path and [Scheduled jobs](jobs.md) for the contract.
