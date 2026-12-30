<!-- provider: batten.jobs.sqlite -->
<!-- store: A SQLite file (data/jobs.sqlite3) plus a supervisor loop inside the local host -->
<!-- evidence: Local tests; safe across processes on one machine -->
<!-- helix:publish audience=developer page=provider-jobs-sqlite kind=reference voice=onboarding budget=300 -->
<!-- helix:source packages/batten/src/batten/jobs/sqlite.py sha256:688ea5bdf2a8aa13 -->
<!-- helix:source docs/helix/guide/developer/jobs.md sha256:b91b97b59dddd918 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-020-scheduled-jobs.md sha256:3a26fd1c46d20ac5 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-021-background-runs.md sha256:f8385d388da39e54 -->

# batten.jobs.sqlite

`SqliteStore` is the local provider of `batten.jobs.schedules/1` and `batten.jobs.runs/1`. A job is a declared function an application starts. A schedule fires a function on a clock. Both produce runs with a handle, a durable record and a state.

## Configuration

`SqliteStore(path)` takes the database file. In the local host, `LocalApplication` takes `job_subject` and `job_interval_seconds`. `job_subject` names an entry in `people` whose `operations` are the application's own authority. Give it its own `people` entry and do not hand it out as a login.

| Setting | Where | Meaning |
|---|---|---|
| `jobs`, `schedules` | `capability_settings` | Declarations. A job id matches `[a-z][a-z0-9-]{0,62}` |
| `job_subject` | `LocalApplication` | The person entry that holds the run's authority |
| `job_interval_seconds` | `LocalApplication` | How often the supervisor checks |
| `max_job_seconds` | `LocalSettings` | The operator's ceiling on a run's time |

## Minimal example

```python
settings = {
    "jobs": [{"id": "import", "function": "run-import", "timeout_ms": 20000, "max_concurrency": 1}],
    "schedules": [{"id": "nightly", "function": "run-import", "when": "0 2 * * *",
                   "timezone": "America/New_York", "catch_up": "none"}],
}
LocalApplication(..., capability_settings=settings, job_subject="worker", job_interval_seconds=15.0)
```

`when` is a five-field cron expression or an ISO 8601 repeating interval no shorter than a minute.

## Local testing

The supervisor runs inside the host, so a test opens the host and lets it tick. A second process that calls `Supervisor.tick()` on the same file cannot double-fire or double-claim, because firing is idempotent per schedule. `batten.jobs.memory` is an in-memory store for unit tests. Tests are in `tests/jobs`.

## Known limits

- A run does not use the authority of the person who started it. It uses the application's own authority, and `started_by` is for audit only.
- `LocalRuntime.open()` fails runs a dead process left running as `interrupted`. It never re-runs them, because the function may not be idempotent.
- If the subject is revoked or loses the operation, schedules suspend with `access_lost`.
- SQLite is a single-machine store.
- No cron command ships, and owner confirmation of a schedule is not built.
