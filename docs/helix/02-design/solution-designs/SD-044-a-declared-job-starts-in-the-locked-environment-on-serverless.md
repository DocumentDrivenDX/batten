---
ddx:
  id: SD-044
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: ADR-018
      kind: informed_by
    - id: ADR-021
      kind: informed_by
    - id: ADR-023
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: ADR-025
      kind: informed_by
    - id: SD-035
      kind: informed_by
    - id: SD-037
      kind: informed_by
    - id: SD-043
      kind: informed_by
    - id: SD-045
      kind: informed_by
    - id: CONTRACT-020
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
---

# SD-044: A declared job on Databricks runs in a locked environment batten controls

**Status**: Accepted by the owner, 2026-12-28. Slice 1 is built (section 9); nothing else is. This record
changes no other record. (The file name still says "starts in the locked environment on serverless", the
first proposal's title; it is kept because renaming a decision record's file was not asked for, and
this title line is the current one.)

**The owner's decisions, 2026-12-28.**
1. **Yes:** the Databricks host runs an application's scheduled jobs inside the App itself, with
   batten's own scheduler, instead of as Databricks Jobs.
2. **Yes:** a firing missed while the App is down is not made up, and no platform alert is raised.
   An optional notice goes through the App's notify channel.
3. **Yes:** the run records live in a new component of the application's own database.

**What accepting this record does not do.** It does not make any of the sentence changes that
section 7 lists in ADR-018, ADR-024, ADR-025, CONTRACT-020, CONTRACT-021, SD-043 and SD-045. Those
records are not edited here. Each change needs the owner's word when the build slice that causes it
comes (section 9), and is made in that slice's pull request.

**The first proposal was rejected.** It had a batten starter file build the locked environment at
every job run (35 to 72 s each, from a package source the job's compute must reach). The owner
answered its first question: "There must be a more reasonable way to do this. Apps should not be
installing dependencies or needing to modify the locks." The other three questions depended on that
starter and are closed. The starter and its token server are kept in section 8, under the alternatives
rejected, with that reason.

**The principle this record now follows.** No application, and no job of an application, installs a
dependency or touches a lock. A job runs in a locked environment that batten already controls.

**Recommendation, in plain words.** The Databricks host runs declared jobs and schedules in its own
process, with batten's own scheduler, as it already does on the local host. There is then no
Databricks job, no second environment and no starter: the work runs in the App's locked,
already-installed environment, as the App's own identity. The one thing it needs that does not exist
is a PostgreSQL store for the run records. Section 5 compares the options; section 6 describes this
one.

**Asked of the owner and answered** (section 11), three questions, none of which needed a workspace
run or a credential:
1. whether the Databricks host runs jobs and schedules in its own process instead of through
   Databricks Jobs;
2. whether a firing missed while the App is down is skipped or fired once, as its schedule says;
3. whether the run records live in a new component of the application's own database.

Everything here is design. Nothing in it was run except what section 3 reports.

## 1. The question

An application declares jobs and schedules. Today the host binds them to Databricks Jobs, and
`job-definitions` prints one Databricks job for each (ADR-018). Every process that starts from a
deployment checks the installed environment against its lock before it does anything else. For the
App, an embedding application and a job, that lock is `databricks-apps`
([ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md) decision 6, as amended by
ADR-025).

The App passes that check. The Apps platform builds it a clean environment from the declared
`requirements.txt` and starts it with `python -P`.

A job on serverless compute does not pass. Its wheel task runs inside the platform's own
interpreter, which has:
- 114 platform packages (environment version 2's list);
- another pip;
- the platform's shell on `sys.path`;
- no `-P`.

**The question:** where can a declared job run so that it is in a locked environment batten already
controls, with no install by the application or its job and no change to a lock? "Locked" means the
start check of ADR-024 passes in it, unchanged.

## 2. What happens today

**The definitions.** `job-definitions` prints a `python_wheel_task`
(`wheel_task` in `packages/batten-local/src/batten/hosting/databricks/_job.py`), built from:
- the `--task-template`;
- package `novirhyza-batten-local` with entry `batten-databricks job`, or the application's
  `--entry-point PACKAGE:NAME`;
- the bundle and deployment paths;
- the approved non-secret settings as `--setting=NAME=VALUE` parameters (`for_definition`,
  `_job_settings.py:45`);
- `run_as` set to the host document's `runAs` principal (`__main__.py:285`).

It writes no `environments`, no retry settings and no queue setting.

**The job command.** It calls `admit` first (`_job_command.py:128`). `admit` compares what is
installed with the lock and the declared wheels (`installed` and `differences` in `_lock.py`). It
also requires `-P`, and a `sys.path` that holds only the standard library and the environment's
`site-packages` (`path_problems` and `safe_path` in `_lock.py`). The principal check comes after it
(`_job_command.py:141`).

**History of the check.**
- The job command has called `admit` since 2026-12-15, when jobs and the embedded host were added
  (d632f244, e13c73cd).
- Until 2026-12-23 the check inside `admit` compared only the versions of about ten named
  distributions (`installed_cohort` and `check_cohort`).
- #290 (7329b0e2) replaced that with a comparison of the whole installed environment with the lock.
- #295 (bcc13efe) added `-P`, `sys.path`, shadowing and installed-twice, the same day.
- ADR-024 (2026-12-24) wrote down the rule that jobs check the `databricks-apps` lock.

So the jobs guide's Limits item "The Databricks entry point ran with a stand-in worker, before the
start check of the whole environment" describes a run that predates the check. It shows nothing
about today's check.

**The independent run of the stock path** (dev workspace, 2026-12-25). The start check refused both
runs with 380 reasons:
- 128 platform distributions "locked absent";
- 39 installed twice;
- 42 files that differ from their `RECORD`;
- about 20 distributions with no `RECORD`;
- about 120 files claimed by two distributions;
- 11 `sys.path` entries outside the allowed ones;
- no `-P`.

The reason appears only in the run's output logs. The run state says only "Workload failed".

**No record says how a job's environment is built.** ADR-025's consequences describe "a serverless
job whose venv is the operator's install file", but only for operator commands. Two applications
on batten each wrote such a launcher by hand for their operator steps: a venv without pip, the
operator's install file, a cleaned environment, then `python -P -m batten.hosting.databricks
<command>`. Batten has none.

**Two jobs paths, and only one is batten's.**
- **The operator path.** `job-definitions` prints the definitions, and the operator creates the
  jobs.
- **Through the host.** `DatabricksBindings.jobs_task`, a public field, builds a `DatabricksJobs`
  backend for the App's and the job's jobs client (`_jobs`, `_capabilities.py:399-411`).
  - The client offers start, status, cancel, pause and history. It has no `declare`, and the host
    never calls `declare`.
  - The task factory is used only by `DatabricksJobs.declare`, which creates or resets each job with
    the factory's task (`declare` and `_upsert`, `batten/jobs/databricks.py:215-230`).
  - The jobs guide documents `declare` for code that builds `DatabricksJobs` itself (the example
    that ends `await backend.declare()`).
  - That backend is built without `run_as` settings. It sets `max_concurrent_runs` to 1 unless the
    job says otherwise (`databricks.py:189`) and writes no queue setting.
- **Who passes `jobs_task` in batten's tree.** No example application passes it.
  - The jobs guide's embedded example passes it (`jobs_api=..., jobs_task=...`), and the guide
    requires it ("needs `jobs_api` and `jobs_task` in its bindings here too").
  - The job command refuses a run without it (`_job_command.py:143-144`).
  - Seven test modules pass `lambda _name, _function: {}`.
  - The probe application on the workspace-run branch of pull request 330 does the same.
  - Applications outside the tree are not visible from it.
- **SD-043 (accepted) removes both fields** in its slice 4: batten builds the jobs API and "a task
  factory that refuses definitions", and setting `jobs_api` or `jobs_task` "is then a type error,
  not a runtime refusal" (SD-043 decision 2).

## 3. What the experiments showed

**Evidence kinds.** Each fact below is one of three kinds:
- **observed on the dev workspace**;
- **shown on this machine**, with a local token server behind the same client code;
- **not observed**.

Experiment 3 ended when the workspace sign-in expired, and the owner stopped workspace work that
day. Its results are kept here and in section 8.

**Setup.** Experiments 1 and 2 on the dev workspace, 2026-12-25, eight runs in all. Every run was on
x86_64 with Python 3.11.10, serverless environment version 2, `max_retries: 0` and
`disable_auto_optimization: true`. "The launcher" in this section means the experimental
`spark_python_task` file, with no dependencies of its own. It is not a proposal.

**The environment.**
- `/usr/bin/python3.11` is on the machine. The job's own environment is a venv of it.
- `python -m venv` fails in `ensurepip`, with no further text. `--without-pip` works in 0.1 s.
- The job environment's pip 24.2 installs into the venv, run as `python -m pip --python VENV
  install --require-hashes --only-binary :all: -r FILE`. The venv then has no pip, which the lock
  allows: tooling may be absent.
- **Install time.** The hashed install alone took 20.0 to 23.3 s in experiments 1 and 2, from the
  package index the serverless environment is configured with.
- **Folder-only install failed.** With `--no-index`, pip stopped at the first locked package
  (`annotated-doc==0.0.7`), because the folder held only batten's five wheels.
- **The install file was a copy.** The experiments installed a copy of the declared
  `requirements.txt` with absolute workspace paths for the five wheels, and without `--no-deps`.

**The start check.**
- With the venv and `-P` but the inherited `PYTHONPATH`, four refusals were left:
  - three platform `sys.path` entries;
  - the platform's `databricks` package directory shadowing the SDK's.
- With `PYTHONPATH`, `PYTHONHOME` and `PYTHONSTARTUP` removed from the child's environment,
  **the start check passed**. That covers `-P`, the locked versions, the `RECORD` digests and the
  declared wheels' archive hashes. So pip 24.2 records the archive hash as pip 24.0 does.

**The sign-in.**
- **Nothing handed over.** Inside the venv the SDK fails: "default auth: runtime: … cannot
  configure default credentials". The platform's runtime sign-in lives in modules found only in the
  platform's interpreter.
- **Host and token handed over.** The launcher built `WorkspaceClient()` in the platform's
  interpreter, where the sign-in type is `runtime`. It took the host from the client's config and
  the bearer token from `config.authenticate()`, and put `DATABRICKS_HOST` and `DATABRICKS_TOKEN`
  into the child's environment only. In the child, `current_user.me()` named the service principal,
  with sign-in type `pat`.
- **Two sign-in methods.** The job's settings put `DATABRICKS_CLIENT_ID` into the environment. With
  a token also present the SDK refuses: "more than one authorization method configured: oauth and
  pat". Setting `DATABRICKS_AUTH_TYPE=pat` in the child removes the conflict.
- **Lifetime.** The token is not a JWT, so its lifetime cannot be read from it.
  `config.authenticate()` returns headers only, with no expiry.

**As the App's service principal.**
- **These steps passed:**
  - the principal check;
  - the database login as the principal;
  - the ledger key read from the secret scope as the principal;
  - the permission ledger. It first answered `permission_pending`, the documented first-run
    refusal; the request was approved and the next run passed.
- The declared function's body ran ("ran as service-principal:<application id> (batch)"), and the
  entry point reported `{"status": "succeeded", "code": null}`.
- The run state was `FAILED`, only because the launcher ended with `sys.exit(0)`. The job runtime
  reports even exit 0 as a failure.

**Start cost.** Experiment 3 measured about 72 s until the launcher was ready on a first start
(install about 24 s), and about 35 s on a later start. This record uses **35 to 72 s**. The
platform's own environment start comes before it and was not measured.

**The right to run as the principal** (observed once, on the dev workspace, on 2026-12-25).
- The App's principal had one role rule, `servicePrincipal.manager`, held by the operator who had
  created the App. No other holder and no user role.
- That operator granted themself `servicePrincipal.user` through the workspace's access-control
  rule-set endpoint. The update replaces the whole rule set, so the existing rule was sent back.
  No admin was needed.
- With `run_as` set, the principal could not read the launcher from the operator's workspace folder
  until it was given `CAN_READ` on that folder.

**Retries and the machine, by setting.** These come from the measurement of 2026-12-25 on the dev
workspace: 72 runs over 20 minutes, environment versions 2 and 3, the same task type.

| Retry settings | First attempt | Repeat of a failing attempt |
|---|---|---|
| Default (neither field) | aarch64, 19 of 19 | One repeat each, on x86_64 |
| `max_retries: 2`, `disable_auto_optimization: true` | aarch64, 2 of 2 | Two each, on x86_64 |
| `max_retries: 0` only | One-time runs: x86_64, 7 of 7. **Saved jobs**, which `job-definitions` produces: the field read back absent, and the first attempt was aarch64 in 3 of 3 | **One repeat**, on x86_64 (2 of 2 failing one-time runs) |
| `disable_auto_optimization: true` only | x86_64, 5 of 5 | No failing task tried |
| `max_retries: 0`, `disable_auto_optimization: false` | x86_64, 5 of 5 | No failing task tried |
| `max_retries: 0`, `disable_auto_optimization: true` | x86_64, 34 of 34 (22 on version 2, 12 on version 3) | **None**: every failing run of the experiments and the independent run had one attempt |

How this reads:
- **No conflict with an application's own runs.** Its step script, with default settings, saw first
  attempts on aarch64 and a repeat on x86_64, as the first row says. The 51 earlier x86_64 first
  attempts counted every set that constrained retries. They were under other settings, not a
  conflicting count.
- **What decides the machine.** The platform appeared to try aarch64 first whenever the task left
  room for a repeat, and x86_64 otherwise. No page documents this, and it may differ on another
  workspace or date.
- **For a job that must run at most once:**
  - Only both fields together gave one attempt.
  - The same settings happened to give x86_64 every time.
  - Neither is promised. The documentation says auto-optimization "can retry a failed task in
    addition to the retries in your retry policy", that `max_retries: 0` means never retry, and that
    serverless compute does not guarantee a CPU architecture.
  - The locks now list the Linux aarch64 builds (landed), so the machine no longer matters for an
    install. Under the recommended design no batten job is a Databricks job, so these settings
    matter only to an application that keeps a Databricks job of its own.
- **Read-back.** The independent run found that `max_retries: 0` is stored and read back only when
  `disable_auto_optimization` is also sent.

**The documentation, otherwise** (read 2026-12-25).
- Creating a virtual environment, or running a second interpreter, inside a serverless task is not
  documented either way.
- The creator of a service principal holds the manager role on it, and a manager must grant
  themself the user role.
- It does not say who holds roles on an App's principal, or whether that principal may be a job's
  "run as".

## 4. What follows from the evidence

- **The platform's interpreter cannot be made locked by anything a job does.** It has 128
  distributions the lock does not list, its own pip, and its own paths. The only way the record
  found to get a locked environment inside a job is to build a second one there (section 8), which
  is what the owner rejected.
- **Two places already run a locked batten environment:** the App, whose environment the Apps
  platform builds from the declared install file, and the local host. Neither installs anything at
  run time.
- **The job's work does not need its own compute.** What a job runs is one declared operation, as
  the bound service principal, through the same host path as a request (`run_job` in `_job.py`
  builds a host with the same admission, the same stores and the same permission check as the App).
  Everything it needs is already in the App's process: the deployment documents, the database login,
  the ledger key, the bindings.
- **The App's identity is the job's identity.** The job's `run_as` is the App's own service
  principal, and the job refuses to run as anyone else (`check_principal`). The App process runs as
  that principal already.

So the question becomes: who fires the clock, and where does the work run? The work should run in
the App's process. The clock can be the platform's or batten's.

## 5. The options

Each option is stated on the same six points. "Only a workspace shows" lists what the repository and
the recorded experiments cannot settle. This record asks for no workspace run.

### Option A. The job is a thin trigger that calls the App

**What it is.** Databricks Jobs keep the schedule, the history, the notifications and the run-as
principal, as ADR-018 decision 2 has it. Each job's one task is a short standard-library file that
runs in the platform's interpreter, installs nothing and imports no batten or application code. It
signs in with the platform's own sign-in, which works in that interpreter (observed, section 3), and
sends `{function, inputs, run key}` to a new route of the App. The App runs the function in its own
process and answers with the run's state. The trigger waits and fails its task if the run failed.

**Identity.** The function runs as the host's batch identity, as today. The App must verify that the
caller is the bound service principal. The host already verifies a presented token against the
workspace's own answer to "who am I" (`WorkspaceMe`, which `check_principal` also does for a job), so
the check is the same one. The caller's token must reach the route in a form the App can verify.

**Failure and retry.**
- An App that is stopped, restarting or redeploying answers nothing. The trigger can retry the same
  request for a bounded time, safely, because the App records the run key before it runs anything and
  answers a repeat with the first run's state. If the App stays down the task fails, visibly, and the
  job's `email_notifications` apply.
- A run that the App's process does not survive is left `running` and is failed as `interrupted`
  when the App next starts. It is never run again (ADR-018 decision 5).
- The platform's own retries stay off (`max_retries: 0` with `disable_auto_optimization: true`,
  section 3), or the key must be shown to be the same across attempts.

**Cost and latency.** No install. The cost is the platform's own start of a small task (not
measured), one request and the polling while the work runs. The serverless task is billed for as
long as it waits. The work itself uses the App's compute, in competition with requests.

**Needs built.**
- a route for the trigger, open only to the bound service principal;
- a durable run record in the application's database (insert once by run key; states `queued`,
  `running`, `succeeded`, `failed`, `interrupted`);
- an executor in the App process with a deadline, a concurrency limit and a bounded drain;
- the trigger file, and a changed `job-definitions` that prints it;
- the operator steps of today: `servicePrincipal.user` on the App's principal for `run_as`,
  `CAN_MANAGE_RUN` on each job, and now `CAN_USE` on the App for the principal (not shown to be the
  right permission).

**Records that change.** The list for the recommended option (section 7) applies in full, except that
ADR-018 decision 2 stays, and the Databricks job definitions and `run_as` stay. In addition:
- ADR-018's consequence "The Databricks entry point exists (`batten-databricks job`) and extends
  admission …" is replaced by the trigger and the route;
- CONTRACT-020 and CONTRACT-021 gain the route as the Databricks host's way in.

**Proven.** The platform sign-in in the platform's interpreter names the service principal
(observed). The in-process executor is the local host's (`HostExecutor`), tested on SQLite.
Nothing of the route, the trigger or the PostgreSQL record.

**Only a workspace shows.**
- Whether a service principal's token is accepted by an App's address, which permission lets it, and
  which identity headers and token the Apps platform then forwards to the App. The host reads
  `x-forwarded-email`, `x-forwarded-user` and `x-forwarded-access-token` today
  (`_apps_headers.py`), which the platform sets for a signed-in person.
- How long the Apps platform keeps one request open.
- Whether the job's run id is the same across the platform's retries of one run.

### Option B. The host runs its own scheduler in the App's process

**What it is.** There is no Databricks job. The Databricks host does what the local host does: a
`Supervisor` ticks inside the process (`LocalJobs` in `hosting/local/_jobs.py`), fires due
schedules into a run store, claims queued runs and runs each as the host's batch identity through the
same host path as a request (`HostExecutor`). Only the store changes: the local host's SQLite file
becomes a PostgreSQL component of the application's own database, the way the permission ledger and
messaging already are (ADR-021, `batten.postgres.messaging`). ADR-018 decision 3 already says
"a PostgreSQL `Store` can implement the same port later".

**ADR-018 decision 3's two reasons for SQLite locally.** The text on main: "SQLite, not the
application's PostgreSQL: that schema is UMF-managed with guard roles, and a job queue there would
need its own migration and grants. SQLite is stdlib, transactional, and shared safely between
processes on one machine."
- *The application's schema is UMF-managed, and a queue there would need its own migration and
  grants.* B does not put the queue there. It uses a component in the batten store schema of ADR-021
  (`batten_store`, made by `stores-migrate`, with its own owner and runtime role), as the ledger and
  audit do. So the reason is met by design, and what is left of it is the one new migration and
  grants of that component, which is question 3.
- *SQLite is stdlib, transactional and shared by processes on one machine.* That is a reason for a
  laptop. An App's disk does not outlive it (ADR-021's reason for putting the audit in PostgreSQL),
  so a SQLite file would lose every run record at a redeploy and could not be shared by two
  instances. It does not carry over.

**Identity.** The batch actor of the host's own service identity, in the process that already runs as
the App's service principal. No second process signs in, nothing checks who the process is, and no
role on the principal is granted to anyone. Access is rechecked at every firing, as the local host
does (`access_lost` suspends a schedule), which Databricks Jobs do not do (CONTRACT-020).

**Failure and retry.**
- **The App is down.** Nothing fires. When it returns, each schedule fires by its own `catch_up`:
  `none` skips what was missed beyond a 60 s grace, `latest` fires once. There is no platform run
  to fail, so nothing alerts; the operator learns from batten's own history of a schedule.
- **The process dies mid-run.** The run is `interrupted` at the next start and never repeated
  (ADR-018 decision 5, unchanged). Today the same is true of a job that dies.
- **Two instances.** A firing is one run by its key, so two ticks make one run. Marking every running
  run `interrupted` at start is right for one process only; the PostgreSQL store must record which
  instance claimed a run and interrupt only a run whose instance has stopped.
- **No platform retries or queue to configure.** `max_retries`, `disable_auto_optimization`, the
  queue and the machine type (section 3) stop mattering, because no Databricks job exists.

**Cost and latency.** No install, no second start, no extra billed compute. A due run starts within
one tick (15 s by default). The work shares the App's compute and its connection budget (ADR-021:
one budget per process).

**The limits the App host has today, and what B adds.** The App's serving host is built with
`max_concurrency` 4 and a 30 s call limit, and no `max_job_seconds` (`Serving.running` in
`_serving.py`). Through that host, a batch actor gets the ordinary 30 s (`call_limit` gives a batch
actor more only when `max_job_seconds` is set), and a job would take one of the four slots that
serve people, so four long jobs would refuse requests. Today's jobs avoid both because `run_job`
builds its own host from `Deployment.job_config` (concurrency 1, the binding's `maxSeconds` as the
ceiling). B does the same inside the App's process: **a second host, with its own concurrency (one
by default, settable in the binding) and the `maxSeconds` ceiling, that only the executor uses.**
Requests then cannot be refused by jobs. What stays shared is the CPU, memory and the database
connection budget (8 store connections), which a limit cannot separate. The recommendation is the
separate pool, and to accept the shared CPU and connections; an application with heavy jobs sizes
the App for them.

**Needs built.**
- a PostgreSQL `Store` as a component under ADR-021, run against the same shared store tests as the
  memory and SQLite stores (ADR-018's own drift signal), on the local database stand-in
  (`tests/lakebase/lakebase_fake.py`);
- the host starts the supervisor with its serving lifecycle, with `recover` first, and a bounded
  drain on shutdown;
- a second host for jobs in the same process (own concurrency, `maxSeconds` ceiling);
- a failure notice through the bound notify channel to the binding's `alertTo` recipients;
- a binding provider for the host document, with the settings `runAs`, `maxSeconds`, a concurrency
  limit and `alertTo`.

**Records that change.** Section 7. It reverses ADR-018 decision 2, and it removes more than it
adds: the `job` command, `job-definitions`, the job entry, the Databricks backend's use, the
operator step for the user role, and every start-check reading of this record's first version.

**Proven.** The supervisor, the firing rules, `catch_up`, idempotent firing, at-most-once recovery and
the executor are built and tested on the local host with SQLite. The PostgreSQL pattern is built for
the ledger, audit and messaging.

**Only a workspace shows.**
- Whether the Apps platform ever stops, restarts or moves a running App on its own (an idle stop,
  a redeploy cadence, a second instance), and how long an App gets after `SIGTERM`. The recommendation
  states what happens in each case; it does not state which occurs.
- Whether a process of an App may keep a background task busy for the length of a long run. Nothing in
  the repository says the platform ends it, and nothing says it does not.

### Option C. A platform job whose environment is already the lock, with no install at run time

**What it is.** The platform supplies, with no install by the job, an interpreter whose installed set
is the `databricks-apps` lock and nothing else.

**What the evidence says.**
- On serverless compute the environment is the platform's own: a version number and a list of
  `dependencies`. The platform installs the list into its interpreter beside its 114 packages.
  Wheels in `dependencies` were tried: 380 refusals (section 2).
- Making a venv in a task is possible (section 3) but is the install the owner rejected, only moved.
- On classic compute, a container image could hold a locked venv built ahead of time. The operator
  cannot create clusters on the dev workspace; the image would be built outside the lock; and the
  task would still start in the platform's interpreter, so the venv must be started from it and the
  sign-in handed over, which is the rejected starter again.

**Identity, failure, cost.** Not applicable: no way is shown to build it. If it existed it would be
as the first version was, with a start that does not install.

**Records that change.** Unknown.

**Proven.** That serverless cannot do it (section 2). **Only a workspace shows:** whether any
compute type offers an interpreter that holds only the lock and the platform's runtime sign-in, with
no install at start. The repository's documentation reading (2026-12-25) found no such page, and
this record does not ask for a run to look.

### Other options considered

- **D1. A jobs lock that admits the platform's packages.** It touches the locks and lets hooks import
  114 unreviewed distributions. Rejected by the owner's rule before this record and by the
  principle now.
- **D2. A clock outside Databricks that calls the App.** Option A with the platform job replaced by a
  scheduler somewhere else. It adds a system to run and loses the platform's history. Not better than
  A or B.
- **D3. A trigger that is not a batten file**, such as a notebook or a SQL `http_request` call. A
  variant of A's trigger. Whether either can carry the sign-in and reach the App is not known here;
  it changes nothing else in A.

### The comparison

| | A. Thin trigger | B. Scheduler in the App | C. Pre-locked job environment |
|---|---|---|---|
| Installs anything at run time | No | No | Not available |
| Touches a lock | No | No | Unknown |
| Where the work runs | The App's process | The App's process | Unknown |
| Who fires | Databricks Jobs | Batten's supervisor, in the App | n/a |
| Identity | Batch identity; the caller must be verified as the bound principal | Batch identity of the process; nothing to verify | n/a |
| App down | Firing fails, visible, retried by the trigger, alerts available | No firing; after return `catch_up` decides; no platform alert | n/a |
| Process dies mid-run | `interrupted`, not repeated | `interrupted`, not repeated | n/a |
| Added latency | Task start (unmeasured) plus a request | One tick, 15 s | n/a |
| New parts | Route, run record, executor, trigger, `CAN_USE` step | Run record, supervisor wiring, binding provider | n/a |
| Operator steps kept | User role on the principal, `CAN_MANAGE_RUN`, job creation | None | n/a |
| Records reversed | None; ADR-018 decision 2 kept | ADR-018 decision 2 | n/a |
| Needs a workspace to know it works | Whether the platform lets the job call the App as the principal | Whether the platform leaves a running App alone | n/a |

**Choice.** B. Both A and B need the same two new parts, the run record in the application's database
and the executor in the App's process, so most of the work is common. B stops there. A adds a route,
a trigger file, a principal check and three platform permissions, every one of which rests on how the
Apps platform treats a service principal's call, which nothing here has observed. B rests only on how
long an App stays up. A's one real advantage is that the platform shows a failed firing; a missed
firing under B is visible only in batten's history. That is question 2. If the owner will not accept
it, A is the next choice, and the work of B's slice 1 and the executor is not wasted.

## 6. The design (Option B)

### Decision 1. The Databricks host runs declared jobs and schedules itself (coordinator's decision)

The host starts the supervisor in its serving lifecycle, in the App's process:
- at start, `recover` fails any run an earlier process left `running`, as `interrupted`;
- then a task ticks every 15 s: fires due schedules, cancels flagged runs, claims queued runs;
- each claimed run is one declared operation, invoked as the host's batch identity, under
  `jobs/run-as/<function>` (CONTRACT-027), on the second host of section 5 (own concurrency, the
  `maxSeconds` ceiling) with `job_limit` as its deadline;
- on `SIGTERM` the supervisor stops claiming, waits a short bound for running work, and leaves what
  is still running to be `interrupted` by the next start.

The client is unchanged: `start`, `status`, `cancel`, `pause`, `next_firings`, `history` over the
store (`StoreBackend`). A hook that starts a job inserts a queued run; the supervisor runs it.

### Decision 2. The run store is a PostgreSQL component in the application's own database (design)

- One component of the stores family of ADR-021, in its schema, made by `stores-migrate`, like the
  ledger and audit. The runtime role may insert and update runs; the application's own schema is not
  touched.
- It implements the `Store` port of `batten.jobs` and passes the same shared tests as the memory and
  SQLite stores.
- A run records the claiming instance and a heartbeat, so `interrupt_running` fails only runs whose
  instance stopped. That changes the port's one method, and the other two stores follow. The method
  returns the ids of the runs it failed, not a count, because the failure notice of Decision 3 and the
  report at start name each interrupted run; `Supervisor.recover` returns them too.
- The key of a run is unchanged: `schedule:<id>:<UTC instant>` for a firing, the caller's key for a
  start. A key is inserted once.

### Decision 3. Identity and access are the host's, not the platform's (design)

- The executor uses the host's batch actor, which `JobIdentity` already builds from the one
  `service-principal:` identity in the host document.
- The host document keeps naming that identity, with its roles and its `jobs/run-as` permission. It
  no longer needs `run_as` to be a principal the operator can impersonate, so the user-role step on
  the App's principal goes away.
- Access is rechecked at every firing: a schedule whose function the identity can no longer call is
  suspended as `access_lost`.

**What role runs the job, and what grants it needs.** Nothing new is granted for the run itself:
- **The actor.** `JobIdentity` builds a `batch` actor for the one `service-principal:` identity of
  the host document. It may call only the declared job functions (and `joined`, if invitations are
  declared) that its roles are granted by the deployment's `grants` (`may_call`), and the permission
  ledger must hold the standing `jobs/run-as/<function>` approval.
- **The database login.** The App's own, the principal's. For the run store it needs only the runtime
  role of ADR-021 that the ledger already uses; `stores-migrate` grants it with the new component.
- **UMF tables.** An application with tables needs the installation's batch role, once:
  `tables-migrate BUNDLE DEPLOYMENT --login ROLE --grant-batch` (`grant_batch` grants the
  installation's `batchRole` to the login, `WITH SET TRUE, INHERIT FALSE`). A job as the same
  principal needed it before, so B adds no grant and removes none. Without it a job over tables is
  refused, as today.
- **What B removes.** The user role on the App's principal, `CAN_MANAGE_RUN` on each job and
  `CAN_READ` on a source folder, which existed only so a separate job could run as the principal.

**What happens to a missed firing: the default is `none`.** A schedule's `catch_up` defaults to
`none` (jobs guide). While the App is down nothing fires. On return the supervisor skips every firing
it missed, except one that fell due within the last 60 s. `latest` fires the most recent missed one
once, never a storm. A firing refused because the job is at its concurrency limit is offered again at
each tick: under `none` for 60 s, then it counts as missed. So under the default an App down over a
nightly firing runs nothing that night, and nothing reports it by itself (next point).

**What alerts when a run fails, and to whom.** Databricks Jobs sent `email_notifications` that the
operator put in the task template. B has no Databricks job, so that goes. Today batten raises no
alert of its own; a failed or `interrupted` run is a run record and an audit entry. B adds one thing:
- **The jobs binding may name `alertTo`, a list of roster recipients.** When a scheduled or started
  run ends `failed` or `interrupted`, the host sends one notice per run through the application's
  bound notify channel (`batten.notify`, with the roster directory the Databricks host already
  builds, `RosterDirectory`), to those recipients. It names the job, the run id, the state and the
  code, never the inputs. It is sent by the host with the batch identity's rights to `notify`, so
  the application must declare and be granted `notify`; the notify limits apply.
- **No channel, or no `alertTo`:** nothing is sent, and the failure is visible in `history` and the
  audit only. The record says so plainly in the guide.
- **What cannot alert:** a firing missed while the App is down, and a run interrupted by a stop.
  The second is reported at the next start (the supervisor knows it just failed them); the first
  leaves no trace at all, which is the cost question 2 accepts. An operator who needs more watches
  the App's own state outside batten.

### Decision 4. What a job is, on the Databricks host (design)

A declared job is a function of the application, run inside the host. It is therefore in the same
locked environment as every request: the application adds no package, and a job needs no
`--entry-point`, no `python -P` start of its own and no deployment of the job's code beside the App's.
A release with hooks runs its jobs with the App's own bindings. The restriction that the stock job
entry refuses such a release disappears with the entry.

### Decision 5. The Databricks Jobs backend is not used by the host (design)

`DatabricksJobs`, `job-definitions` and `batten-databricks job` are not used by the Databricks host.
Removing them is slice 3. An application may keep Databricks jobs of its own for work that is not a
batten job; batten neither creates nor starts them.

### Decision 6. The binding (design)

The host document's jobs binding keeps `runAs` (now only the name of the service identity) and the
optional `maxSeconds`, and gains a concurrency limit (default 1) for the jobs' own host and an
optional `alertTo` (Decision 3). Its provider names the PostgreSQL store instead
of `batten.jobs.databricks`. Preparation writes it from the same `--jobs FILE` (jobs, schedules,
resource) with no `prefix`.

## 7. Records that change

Each change is made in the pull request of the slice that builds it, and **needs the owner's word
when that slice comes**. None is made by this record or by its acceptance, and none of these files
is edited here.

**ADR-018** (proposed; its acceptance is question 1).
- Decision 2, "Databricks schedules and runs on Databricks Jobs. Batten does not run its own clock on
  Databricks Apps: an app's compute can stop, and Jobs already provide schedules, queueing, retries,
  history and a run-as principal. … `start` uses `run-now` with an idempotency token." Replaced:
  the Databricks host runs the supervisor in its own process over a PostgreSQL store.
- Decision 3's last sentence, "a PostgreSQL `Store` can implement the same port later." Becomes the
  Databricks host's store.
- "Over a Batten clock on Databricks: It would stop when the app's compute stops, duplicate Jobs, and
  give schedules a second source of truth in the workspace." Replaced by the owner's reason (a job
  cannot run in the locked environment on serverless, and the App must not install) and by the cost
  question 2 accepts.
- The trade-offs "Databricks reports concurrency overflow after the fact; it cannot express a cron
  restricting both day-of-month and weekday; it does not recheck access at firing" no longer hold for
  the Databricks host.
- The consequences about the Databricks entry point, the stock entry point's refusal of hooks, and
  "the printed definitions carry the approved, non-secret settings as task parameters" are removed.
- Decision 5 (at-most-once) is unchanged.

**ADR-024.**
- Decision 6, "Everything that starts from a deployment calls `admit`: the App, an embedding
  application, jobs and operator commands." Remove "jobs".
- The paragraph after the digests, "…the Linux aarch64 … wheels of every locked distribution, for
  serverless jobs that run on either Linux machine type …". Its stated reason no longer applies to
  `databricks-apps`: no job installs it. The owner accepted the entries, and removing them is a lock
  change, which this record does not ask for. The sentence should say so, or the entries be removed
  at a later lock change by the owner's choice.
- Decision 1 ("defined only for CPython 3.11 on Linux x86_64") is still unamended after the aarch64
  change, as before; this option does not change that.
- No other sentence. Decision 4 ("The App installs exactly the declared install file") and ADR-023
  decision 4 need no new reading, because nothing installs at start.

**ADR-025.**
- Decision 4, the `databricks-apps` line, "the App …, an embedding application (`embedded`), `job`,
  and `lakebase-probe`". Remove `job`.
- Decision 4's `databricks-operator` line lists `job-definitions`; it goes when the command goes.
- The operator commands that run in a serverless job whose venv is the operator's install file
  (ADR-025's consequences) are not changed and are not the application's jobs. They still install the
  operator's own file. That is outside this record.

**CONTRACT-027.** No sentence changes. The row "Jobs, schedules | `jobs/run-as/<function>` |
standing | service identity, cadence | operator" and "a scheduled run as a service identity" remain
true: the same permission, the same actor.

**CONTRACT-020.**
- "Databricks runs a schedule as its own `run_as` principal and does not recheck. Batten's entry
  point refuses a run whose process is not the service principal the host binds (ADR-018)." The
  Databricks host rechecks, as the local host does.
- "A platform scheduler may refuse a rule it cannot express (`unsupported_schedule`)." No longer
  applies on Databricks.
- "The Databricks host passes it as a job parameter and invokes it as that operation inside the job;
  it is in no Databricks job name, which is built from `id`." Replaced by the local sentence.

**CONTRACT-021.** The same sentences about the function (its section repeats them); "`max_concurrency`
refuses a new run with `backpressure` locally; on Databricks the …" becomes the same on both; "the
local store keeps every run, and Databricks applies its own retention" becomes the store's own
retention, still open.

**SD-045.** The Databricks host paragraph about the job name `<prefix>.job.<id>` and the task key,
and the sentence that "the Databricks host already did" invoke the function as an operation, change
to the in-process path.

**SD-043 (accepted).** Slice 4 and decision 2: `jobs_api` and `jobs_task` still go, but batten builds
no Databricks jobs client and no task factory that refuses definitions, so that part of slice 4
shrinks. "The jobs client" paragraph and decision 5's "In a job it is the compute's ambient
identity" have no subject.

**SD-037.** No change. A scheduler task in the host's own process is not a second process or a
secondary runtime, so rules 1 and 8 hold as written, with no reading to ask for.

**Jobs guide, `docs/SERVICES.md`, ROADMAP.** The guide's Databricks section, "What a run executes",
"What the job's compute needs", "Who a job runs as" and the two Limits items about the Databricks
entry point become the in-process description; the jobs row of `SERVICES.md` names the PostgreSQL
store; the ROADMAP item "A declared job in the locked environment on serverless" is replaced.

## 8. Alternatives rejected

**The first proposal: a batten starter that builds the locked environment at every job run.**
Rejected by the owner: "There must be a more reasonable way to do this. Apps should not be
installing dependencies or needing to modify the locks."
- A `spark_python_task` ran batten's standard-library file `launch.py` in the platform's interpreter.
  It built a venv without pip, installed the declared install file with hashes from the package
  source, and started the host in it with `python -P` and an allow-list environment.
- Because the venv cannot reach the platform's own sign-in, the starter served a small HTTP
  token server for the run's life, answering the child through a handed-over address.
- Its costs were what the owner saw: 35 to 72 s at every run, a package source the job's compute
  must reach (and restricted-egress allowances), a second Python process with an HTTP server beside
  the host (needing a reading of SD-037 rules 1 and 8), two readings of accepted sentences
  (ADR-024 decision 6, ADR-023 decision 4), an unpinned trust base before the host, and a user-role
  step on the App's principal.
- What it showed, and is kept in section 3: the venv, the pinned install, the passing start check, the
  sign-in handover and the token's expiry.

**Also rejected, from the first version:**
- **A jobs profile that admits the platform's packages**, its pip, its `sys.path` and no `-P`. It
  breaks the rule that a host starts only from the hash-pinned lock.
- **Wheels in the job environment's `dependencies`.** They install into the platform's interpreter
  and the check refuses it: 380 reasons.
- **A folder of every locked wheel installed with `--no-index`.** A second package source.
- **A custom container on classic compute.** Outside the lock, and the operator cannot create
  clusters on the dev workspace.
- **uv instead of pip.** uv writes no archive hash into `direct_url.json` (ADR-024).
- **A venv with pip from `ensurepip`.** It fails on the machine.
- **Batten installed into the platform's interpreter.** It runs batten's code in the interpreter the
  check refuses.
- **Handing a token as a parameter, a file, a pipe or an environment copy.** Parameters and files
  are readable or outlive the process; a copy ended the run's sign-in at its own expiry
  (Unauthenticated at 120 s on this machine).

## 9. Slices, order and size

None needs a workspace sign-in. Each merges on local evidence.
1. **The PostgreSQL run store.** About 300 lines and 300 of tests. **Built** (nothing in a host uses it yet).
   - the `Store` port's PostgreSQL component under ADR-021, with its migration;
   - the instance and heartbeat columns, and `interrupt_running` changed on all three stores to return the interrupted run ids;
   - the shared store tests run against the local database stand-in.
   - What slice 1 settled: the heartbeat is written by `claim` and `cancel_requested`, which the
     supervisor calls on every tick, and `interrupt_running` fails a running run only when its
     heartbeat is older than a lease of 60 s. A process restarted inside that lease leaves its runs
     `running` until `recover` runs again, so slice 2 calls `recover` at start and on later ticks.
2. **The host runs the supervisor.** About 200 lines and 200 of tests.
   - the supervisor in the Databricks host's serving lifecycle, with `recover`, the executor over a
     second host with its own concurrency and ceiling, the access check and the bounded drain;
   - the failure notice to `alertTo` through the bound notify channel;
   - the binding provider and `--jobs FILE` preparation;
   - a case on the local stand-in: a schedule fires, a run succeeds, the process is killed and the
     run is `interrupted`, a second process makes no second run.
3. **The removal.** Delete the Databricks job command, `job-definitions`, `_job*` modules and the
   Databricks backend's use, with SD-043's slice 4; change the records of section 7 and the jobs
   guide.

Order: slice 1, slice 2, slice 3. SD-043's slice 4 can land before or with slice 3.

**A later confirmation, not a slice.** When a workspace sign-in exists, one run of an App with a
schedule shows the points of section 10. It gates nothing here.

## 10. What remains unproven

- **The App's lifetime on the platform.** Whether and when the platform stops, restarts or moves a
  running App, whether a second instance can run, and how much time `SIGTERM` gives. The design is
  safe for each (a missed firing is skipped or fired once, a killed run is `interrupted`), but which
  happens is not known.
- **A long background task in the App's process.** Nothing here shows whether the platform allows
  hours of work there, or what it does to request latency.
- **The PostgreSQL store.** Not built. Its behaviour with two instances is design.
- **The run's own sign-in inside the process.** The model call and database credentials in a run
  use the App's refreshed credentials, as a request does, so the sign-in-lifetime question of the
  first version does not arise. Not run.
- **The platform's start of a trigger and a service principal's call to an App** matter only if the
  owner chooses Option A. They are not asked.
- **Operator commands in a serverless job** still install the operator's own file. Outside this
  record.

## 11. The owner's questions, and the answers

**The first proposal's questions 1 to 4 are closed.** The owner rejected the first; the others
depended on it.

**The owner's answers, 2026-12-28: yes to questions 1, 2 and 3.** The questions and the costs the
owner accepted are kept below.
- **Answer to question 2, in plain words:** a firing missed while the App is down is not made up, and
  there is no platform alert. An optional notice goes through the App's notify channel. A schedule's
  own `catch_up: latest` remains in CONTRACT-020 as the application's explicit choice; this answer
  does not remove it, and whether the Databricks host keeps offering it is for the owner's word at
  slice 2.

**Question 1. Does the Databricks host run declared jobs and schedules in its own process, with
batten's scheduler, instead of through Databricks Jobs?**
- **Yes costs:** it reverses ADR-018 decision 2, and Databricks's run history and failure alerts no
  longer cover batten's jobs.
- **No costs:** a job must run in a Databricks job, and the only ways found are the starter the owner
  rejected or Option A, which adds a route, a trigger and three platform permissions that rest on
  untested platform behaviour.
- **Recommendation: yes.** It meets the principle with the least new: nothing installs, no lock
  changes, the work runs in the environment the App already passes the start check in.

**Question 2. Do you accept that a schedule fires only while the App runs, so a firing missed while
it is down is skipped or fired once on return, as the schedule's own `catch_up` says?**
- **Yes costs:** a firing missed while the App is down is skipped under the default `catch_up: none`
  and leaves no trace; a run that fails or is interrupted alerts only the `alertTo` recipients
  (Decision 3, section 6), and only if a notify channel is bound.
- **No costs:** Option A, with its platform run to fail and notify.
- **Recommendation: yes.** The app's own `catch_up` already says what a missed firing means, and an
  operator can read `history`. Batten should say so in the guide.

**Question 3. May the run records live in a new component of the application's own database, made by
`stores-migrate` like the permission ledger and the audit?**
- **Yes costs:** one more component to migrate, in the schema of ADR-021.
- **No costs:** there is no place for the runs; the only other stores in the tree are a local SQLite
  file and memory, neither durable on an App.
- **Recommendation: yes.**
