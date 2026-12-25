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
    - id: CONTRACT-020
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
---

# SD-044: A declared job starts in the locked environment on serverless job compute

**Status**: Proposed. Nothing is built. This record changes no code and no other record. Section 10
carries the text that ADR-018 and the jobs guide would take, to be applied in the slice that builds
it.

**One question goes to the owner** (section 13). It reads two accepted sentences anew: ADR-024
decision 6 and ADR-023 decision 4. Everything else in section 4 is design.

Decisions taken by the coordinator of this work, from the owner's stated rules, are marked
**coordinator's decision**. They are not the owner's own answers, and he can change any of them.

## 1. The question

An application declares jobs and schedules. The host binds them to Databricks Jobs, and
`job-definitions` prints one Databricks job for each (ADR-018). Every process that starts from a
deployment checks the installed environment against the `databricks-apps` lock before it does
anything else. That covers the App, an embedding application and a job
([ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md) decision 6).

The App passes that check. The Apps platform builds it a clean environment from the declared
`requirements.txt` and starts it with `python -P`.

A job on serverless compute does not pass. Its wheel task runs inside the platform's own
interpreter, which has:
- 114 platform packages (environment version 2's list);
- another pip;
- the platform's shell on `sys.path`;
- no `-P`.

**The question:** what is the smallest design in which a declared job runs in exactly the locked
environment on serverless job compute? No lock is widened, and the start check is not weakened.

## 2. What happens today

**The definitions.** `job-definitions` prints a `python_wheel_task`
(`packages/batten-local/src/batten/hosting/databricks/_job.py:165-203`), built from:
- the `--task-template`;
- package `novirhyza-batten-local` with entry `batten-databricks job`, or the application's
  `--entry-point PACKAGE:NAME`;
- the bundle and deployment paths;
- the approved non-secret settings as `--setting=NAME=VALUE` parameters (`_job_settings.py:45-63`);
- `run_as` set to the host document's `runAs` principal (`__main__.py:276`).

It writes no `environments` and no retry settings.

**The job command.** It calls `admit` first (`_job_command.py:131`). `admit` compares what is
installed with the lock and the declared wheels. It also requires `-P`, and a `sys.path` that holds
only the standard library and the environment's `site-packages` (`_lock.py:99-125, 254-286,
429-464`). The principal check comes after it (`_job_command.py:144`).

**History.**
- The job command has called `admit` since 2026-12-15, when jobs and the embedded host were added
  (d632f244, e13c73cd).
- Until 2026-12-23 the check inside `admit` compared only the versions of about ten named
  distributions (`installed_cohort` and `check_cohort`).
- #290 (7329b0e2) replaced that with a comparison of the whole installed environment with the lock.
- #295 (bcc13efe) added `-P`, `sys.path`, shadowing and installed-twice, the same day.
- ADR-024 (2026-12-24) wrote down the rule that jobs check the `databricks-apps` lock.

So the jobs guide's 2026-12-15 serverless run (`docs/helix/guide/developer/jobs.md:295-298`)
predates the check that compares the whole installed environment. It shows nothing about today's
check.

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
  backend for the App's and the job's jobs client (`_capabilities.py:382-392`).
  - The client offers start, status, cancel, pause and history. It has no `declare`, and the host
    never calls `declare`.
  - The task factory is used only by `DatabricksJobs.declare`, which creates or resets each job with
    the factory's task (`batten/jobs/databricks.py:215-230`).
  - The jobs guide documents `declare` for code that builds `DatabricksJobs` itself
    (`jobs.md:102-113`).
  - That backend is built without `run_as` settings.
- **Who passes `jobs_task` in batten's tree.** No example application passes it.
  - The jobs guide's embedded example passes it (`jobs.md:150`), and the guide requires it
    (`jobs.md:163`).
  - The job command refuses a run without it (`_job_command.py:146-147`).
  - Eight test modules pass `lambda _name, _function: {}`.
  - The probe application on the workspace-run branch of pull request 330 does the same.
  - Applications outside the tree are not visible from it.

## 3. What the experiments showed

**Setup.** Two experiments on the dev workspace, 2026-12-25, eight runs in all. Every run was on
x86_64 with Python 3.11.10, serverless environment version 2, `max_retries: 0` and
`disable_auto_optimization: true`. The launcher was a `spark_python_task` file with no
dependencies of its own.

**The environment.**
- `/usr/bin/python3.11` is on the machine. The job's own environment is a venv of it.
- `python -m venv` fails in `ensurepip`, with no further text. `--without-pip` works in 0.1 s.
- The job environment's pip 24.2 installs into the venv, run as `python -m pip --python VENV
  install --require-hashes --only-binary :all: -r FILE`. The venv then has no pip, which the lock
  allows: tooling may be absent.
- **Install time.** The whole hashed install took 20.0 to 23.3 s, from the package index the
  serverless environment is configured with.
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
- **Time.** About 22 s until the launcher was ready, 34 to 38 s for the whole task. The platform's
  own environment start is not counted.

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
  - If the platform starts placing such tasks on aarch64, they stop in the launcher (decision 8).
- **Read-back.** The independent run found that `max_retries: 0` is stored and read back only when
  `disable_auto_optimization` is also sent.

**The documentation, otherwise** (read 2026-12-25).
- Creating a virtual environment, or running a second interpreter, inside a serverless task is not
  documented either way.
- The creator of a service principal holds the manager role on it, and a manager must grant
  themself the user role.
- It does not say who holds roles on an App's principal, or whether that principal may be a job's
  "run as".

## 4. Decisions

### Decision 1. A launcher task builds the locked environment for each start (design)

The job's task is a `spark_python_task` whose file is batten's launcher. On every start, in the
platform's interpreter, the launcher:
1. builds a venv without pip from the machine's Python 3.11;
2. installs the declared install file into it, with hashes required;
3. starts the job in that venv as a child process, with `python -P` and without the platform's
   `PYTHONPATH`.

The child is the whole host. `admit`, the principal check, the bindings and the run are unchanged,
and the start check is exactly as strict as in the App.

A serverless machine keeps nothing between runs, so the environment is built for each start. That
costs about 22 s and depends on the package source (decision 3).

### Decision 2. The launcher is a stdlib file written by preparation (coordinator's decision)

**The file.** The launcher's source is a module of `novirhyza-batten-local`, in the standard
library. `prepare_databricks_app.py` copies it, byte for byte, into the deployment folder as
`launch.py`. It is the same file for every deployment of one batten release.

**Its interface.**

```text
launch.py --install FILE --install-sha256 HEX --targets TARGET[,TARGET]
          --module MODULE -- ARGUMENTS...
```

- `--install` is the absolute path of the deployment's declared install file. pip runs in that
  file's folder, so its `./wheels/` lines resolve as in the App.
- `--targets` lists the lock's targets (decision 8).
- The child runs `python -P -m MODULE ARGUMENTS...` (decision 5).

**Operator commands are outside this record.** The applications' own step launchers duplicate this
mechanism for operator commands. A later record settles them, after the owner's answers on ADR-025.

**Pin, for drift.** The host document declares the file as `launcher: {path, sha256}`, so the
environment digest pins it, and `load` in the child refuses a `launch.py` that differs.
- That detects a stale or replaced launcher **only when it still starts the honest child**.
- A changed launcher runs first, holds the run's token, and decides whether and how the child
  starts. So the pin detects drift, not an attack (section 9).

**The trust base, stated plainly.** Everything before the child is unpinned:
- the platform's interpreter and its start-up (the task runs under the platform's Python shell);
- the platform's pip 24.2, which performs the install;
- the platform's `databricks.sdk`, which the launcher imports for the sign-in.

What is bounded, and what is not:
- The hashes bound what pip can install, and the child's `admit` bounds what the host runs.
- Nothing bounds what the platform's interpreter does with the run's credential. That was equally
  true of today's wheel task, where everything ran in it.
- The launcher runs in that interpreter by necessity, and the SDK import adds nothing to that trust
  base.
- There is no smaller sign-in. The SDK's `runtime` sign-in is a thin wrapper over the platform's
  `dbruntime` modules, and importing those directly would swap a documented interface for an
  undocumented one with the same trust.

**What verifies it.** CI runs the launcher with a stand-in for the sign-in against a fabricated
deployment, on Linux x86_64 and Python 3.11, reusing `scripts/apps_profile.py`'s install. It shows:
- the child passes `admit`;
- the launcher refuses a changed install file and an unlisted target;
- a package added to the base interpreter does not reach the venv.

### Decision 3. The launcher installs from the same package source as the App, with hashes required (coordinator's decision)

One source of packages per installation: where the App can install from, the job can.
- **The index.** The launcher runs pip with the job environment's configured index: the package
  index, or the default repository a workspace admin has set for serverless.
- **Batten's and the application's wheels** come from the deployed source folder, as in the App.
- **Hashes.** Every line carries its hashes, and `--only-binary :all:` is set. So the source cannot
  change what is installed, and nothing runs code at install time. This is ADR-024 decision 4's
  file, with its hashes, from its source.

**What this costs.**
- **Reachability.** Every start depends on that source being reachable. If it is not, the start
  stops before any of the application runs (decision 8).
- **Restricted outbound access.** A workspace with restricted outbound access needs the same
  allowance, or the same mirror, that the App needs. It needs it on serverless job compute's network
  policy, which is set separately from the App's.
- **One install per start.** Each start is one install from that source. A job that starts other
  jobs adds one install per started run.

**Not chosen:** a folder of every locked wheel, installed with `--no-index`.
- It is a second source beside the App's.
- It holds the 61 locked wheels for each target.
- It must be refreshed with every lock change.

### Decision 4. The sign-in reaches the job process in its environment (design)

**The handover.**
- In the platform's interpreter the launcher builds `WorkspaceClient()` (sign-in type `runtime`) and
  takes the workspace host and a bearer token.
- It puts three values into the child's environment and nowhere else: `DATABRICKS_HOST`,
  `DATABRICKS_TOKEN` and `DATABRICKS_AUTH_TYPE=pat`.
- They are not printed, not in a file, not on the command line and not in the job's parameters.
- The sign-in type is set because the job's settings also put `DATABRICKS_CLIENT_ID` into the
  environment, and the SDK refuses two methods.

**Why this is acceptable.**
- **What the credential can do.** Everything the job's `run_as` principal can do through the
  workspace API. It is the credential the platform's runtime sign-in gives any code in today's wheel
  task.
- **Who can read it on the machine.**
  - The child, through its environment.
  - The launcher, in memory.
  - Any process of the same operating-system user, through `/proc/<pid>/environ`.
  - The documentation says nothing about other tenants of a serverless machine. Nothing beyond the
    run's own processes was seen.
- **Whether application code can read it.** Yes, and that is no new reach.
  - In today's wheel task, the same code can call `config.authenticate()` itself.
  - In the App, the platform puts the App's own `DATABRICKS_CLIENT_ID` and
    `DATABRICKS_CLIENT_SECRET` into the host process's environment, where hooks and application code
    run. The headless-browser guide notes that the secret "stays in the host". Application code in
    the App can already read a long-lived OAuth secret, which is more than a run's token.
- **Why the environment, not a pipe.** It is the smallest sound handover.
  - Handing the values over a pipe and building the client explicitly would change the public
    `bindings()` signature, which takes nothing.
  - It would make batten pass a client to every place that builds one, while the application's own
    `WorkspaceClient()` and batten's principal check both read the environment.
  - It gains nothing, because the application must hold a usable credential either way.

**How long it lives.**
- Not known; the token is not a JWT.
- It matters inside a run as well as at its start:
  - a model alias's application credential calls `WorkspaceClient().config.authenticate` on every
    model call (`_model_serving.py:23-33`);
  - a new database connection asks the SDK for a fresh database credential.
- A run of one application has no time ceiling and a worst case of about 40 minutes.

**[Pending, experiment 3: the token's lifetime on an 80-minute run; whether a model call and a new
database connection after that time are refused; and whether the entry point notices.]**

**A handover that refreshes.**
- The locked `databricks-sdk` 0.173.0 has the `metadata-service` sign-in. It needs `host` and
  `metadata_service_url`, and expects `access_token`, `token_type` and `expires_on` from the
  endpoint (`credentials_provider.py`, `MetadataServiceTokenSource`).
- The launcher would serve fresh tokens on a loopback address for the child's lifetime.

**[Pending, experiment 3: whether that sign-in works from the venv against a server in the launcher,
and what a process on the machine needs in order to read a token from it.]**

If it works and the plain token cannot outlive a run, the record takes the refreshing handover and
says who can ask the loopback server.

**Who starts the run.** **[Pending, experiment 3: each of these through the launcher and as the
App's principal:]**
- a run started by the App through batten's jobs path (the principal's `CAN_MANAGE_RUN`);
- a run fired by the schedule;
- a run started by another job's child, through the jobs API with the handed token, as one
  application's start jobs start its watch runs.

### Decision 5. The child's start line keeps `--entry-point` (coordinator's decision)

**The command.** `<venv>/bin/python -P -m <module> <arguments>`, in a fresh temporary working
directory.
- **Stock path:** `batten.hosting.databricks job …`.
- **Embedded application:** a batten module, `batten.hosting.databricks.entry_point`, whose first
  argument is the application's `PACKAGE:NAME`. Before it imports anything of the application, it:
  1. applies the `--setting` values;
  2. loads the deployment's documents against the environment digest, with the same `load` that
     `admit` uses;
  3. **refuses unless `PACKAGE` is the deployment's one declared application distribution** (the
     declared wheel that is not one of batten's own), with a plain message: "the entry point
     PACKAGE:NAME is not the declared application distribution <name>" (coordinator's decision).

  A job therefore cannot be pointed at a console script of a dependency. Then it:
  4. finds the distribution `PACKAGE` with `importlib.metadata`;
  5. finds its `console_scripts` entry `NAME`, and refuses if it is missing;
  6. sets `sys.argv` to the entry's name and the remaining arguments;
  7. loads the entry point and calls it.

  The application's `main` then calls `embedded.job_main(bindings)`, which runs `admit` and the rest
  as today.
  - Under `-P`, `importlib.metadata` sees only the venv's `site-packages`.
  - Whoever sets `PACKAGE:NAME` can edit the job definition anyway, so the refusal is about mistakes,
    and keeps "the job starts the application" true. It adds no defence against that person.

**This holds.**
- `job-definitions` keeps `--entry-point PACKAGE:NAME`.
- Applications keep their `[project.scripts]` entry and need no `__main__` guard.
- The start line is still `python -P -m <module>`, as ADR-024's consequence says. A console script
  itself would put its folder on `sys.path` (ADR-025).
- The new module selects no profile. Its one check is the application distribution above.

**Environment.** The launcher's environment, with three changes:
- `PYTHONPATH`, `PYTHONHOME` and `PYTHONSTARTUP` removed;
- the three sign-in values of decision 4 added;
- nothing else changed.

**Executables.** The child keeps the machine's `PATH`. Batten promises no executable on serverless.
An application that needs one, such as `git`, depends on the platform image, outside the lock and
outside this record. `node` for a prepared worker is out of scope (coordinator's decision), and
SD-037 bars Node from hosts.

**Not chosen:**
- **`--entry-module MODULE`.** It changes `job-definitions`' interface, and every application's job
  module would need a `__main__` guard.
- **`python -I`.** It is stricter, but it differs from ADR-024's start line and has not run.

### Decision 6. The printed definition, and `job-definitions` as the only writer (design)

**What `job-definitions` prints** for each job and schedule:
- a `spark_python_task` whose `python_file` is `<--deployment-path>/launch.py`;
  - its parameters are the launcher's own (decision 2), then `--`, then today's arguments unchanged:
    bundle, deployment, `--function`, `--inputs`, `--run-key`, `--run-id`, `--started-by`,
    `--issued-at` and the `--setting` values;
  - `--install` is `<--deployment-path>/<the declared install path>`, the path the host document
    already declares relative to the deployment folder. No new path argument is needed.
- an `environments` entry with `environment_version: "2"` and no dependencies, and the task's
  `environment_key`;
- `max_retries: 0` and `disable_auto_optimization: true` on the task;
- `run_as` as today.

Environment version 2 is the only supported one with Python 3.11, and its support ends on
2027-11-21.

**The arguments.**
- **`--bundle-path` and `--deployment-path`** stay the absolute workspace paths of the bundle and the
  deployment folder, passed to the child unchanged. The source folder is the folder of the declared
  install file, which by default is the deployment folder's parent (`--app-source`).
- **`--task-template`** stays as an allow-list. It may set only `timeout_seconds`,
  `email_notifications`, `webhook_notifications`, `notification_settings` and `health`, and any other
  key is refused with its name. An application's template that lists its wheels in `libraries`, or
  names another task type, is therefore refused with a reason, not silently ignored.

**`job-definitions` is the only writer** (coordinator's decision, in SD-043's form). The host never
writes a job definition.
- The host's jobs backend gets a task factory that refuses, so a `declare` through it stops with a
  plain message: "job definitions come from job-definitions".
- **Without SD-043:**
  - The host builds the jobs client from `jobs_api` alone.
  - An application that passes `DatabricksBindings.jobs_task` is refused at start, in the App and in
    the job, at once and with no release of warnings: "jobs_task is no longer used: job definitions
    come from job-definitions".
  - There is no path to keep alive beside the new one, since the host never used the factory except
    in a `declare` nobody calls.
  - The job command's check that requires `jobs_task` (`_job_command.py:146-147`) goes with it.
- **With SD-043**, batten builds the jobs client itself, and the name is gone.
- **The application's change**, a step of slice 2: drop `jobs_task` from the bindings. Section 2
  lists the passers that batten's tree shows.
- **Code that builds `DatabricksJobs` itself** and calls `declare` with its own task is outside the
  host. It replaces the launcher, as editing the job definition does (section 9). On the Databricks
  host, definitions come only from `job-definitions`, and no new public factory is added.

### Decision 7. The right to run as the App's principal is a documented operator step (coordinator's decision)

No operator command is added.

**The user role.**
- The operator reads the App principal's role rules first, in the workspace settings (Identity and
  access, Service principals, Permissions) or from the access-control rule-set endpoint.
- If they hold `servicePrincipal.manager`, they grant themself `servicePrincipal.user`, sending the
  existing rules back.
  - That was observed for the App's creator on the dev workspace on 2026-12-25.
  - The documentation does not say who holds roles on an App's principal.
- Otherwise a manager grants it: an account admin, or whoever holds the manager role.
- Do not grant it to the workspace `users` group.

**Reading the folder.**
- The principal gets `CAN_READ` on the folder of the deployed source (the launcher, the install file
  and the wheels).
- That folder should be one the operator creates for the deployment, outside any person's home,
  with the operators as its managers.
  - A source folder under a person's home ties the deployment to that person, and the grant would
    sit inside their home.
  - Not a shared folder with a default grant to all users either, because anyone who can write the
    folder can change what the job runs.
- The folder must stay as deployed. A re-synced source that differs is refused at start by the
  install file's declared hash and the environment digest.

**Starting the job.** The principal holds `CAN_MANAGE_RUN` on each job it starts, as the guide
already says.

**Not tied to the App's principal.** Batten's design does not require the job to run as the App's
principal. `runAs` is the one `service-principal:` identity in the host document
(`_deployment.py:464-476`). Another principal would need its own database role, read access to the
scope, and the folder grant. Nothing in batten provisions those.

### Decision 8. The CPU architecture, and every stop before the host (design; the lock question is open with the owner)

**The check.** Before it creates anything, the launcher compares the machine (`sys.platform`,
`platform.machine()`, Python major and minor) with `--targets`.
- **The lock lists the machine's target.** The launcher installs it. The install file carries every
  locked hash for every target, so pip picks the matching wheels.
- **It does not.** The launcher stops before it creates the venv or starts any of the application,
  with a plain reason: "this machine is linux-aarch64-py3.11; the lock lists only
  linux-x86_64-py3.11; nothing of the application ran". The task fails, and the reason is in the
  run's output.

**What a stop before the host means.** The same follows from every stop before the host starts:
- no listed target;
- an unreachable package source;
- a failed venv;
- a platform abort before the child runs.

Under ADR-018 decision 5 a run is at most once, and only `max_retries: 0` together with
`disable_auto_optimization: true` gave one attempt (section 3). So:
- The run is not repeated. Nothing of the application ran: no ledger entry, no audit record, no
  effect.
- **A scheduled firing so stopped is lost**, and the next comes at its time. It is visible only as a
  failed run whose output names the reason.
- A repeat would be safe in this case, because nothing ran. But the platform cannot be told to repeat
  only a stop before the host; its retries also repeat a run that failed after effects.

**`catch_up` (CONTRACT-020)** does not recover it, on either host.
- `catch_up: latest` fires once the most recent firing missed during downtime. The local supervisor
  implements it (`batten/jobs/_supervisor.py:46-52`). The Databricks backend does not use it
  (`batten/jobs/databricks.py` has no reference to it), so on Databricks it has no effect today.
- A stop in the launcher is not a missed firing in either sense. The firing happened and its run
  failed, and at-most-once governs it.

If the owner lets the locks list the Linux aarch64 builds, the architecture stop disappears. The
other stops remain.

### Decision 9. The launcher ends without `sys.exit` (design)

- When the child exits 0, the launcher returns normally.
- When the child exits non-zero, or the launcher stops itself, it raises an exception that names the
  reason and the child's exit code. The job runtime reports even `SystemExit(0)` as a failure.
- The child's output passes through unchanged.

## 5. What each process does after the change

**The launcher**, in the platform's interpreter, in this order:
1. Compare the machine with `--targets` (decision 8).
2. Hash `--install` and compare it with `--install-sha256`.
3. `python3.11 -m venv --without-pip <tmp>/batten-venv`.
4. Run `python -m pip --python <venv>/bin/python install --require-hashes --only-binary :all:
   -r <install file>`, in the install file's folder.
5. Get the host and token (decision 4).
6. Start the child (decision 5), wait for it, and end (decision 9).

**The child** runs today's job command unchanged: `apply`, `admit`, the run request,
`check_entry`, the principal check, `bindings()`, then `execute_job`. The only addition is that
`load` compares `launch.py` with its declaration.

**The application's code** does not change.

## 6. With and without SD-043

SD-043 (draft, not accepted) moves the model, the secrets source and the jobs client into the
approved documents. This record depends on none of it. It contradicts one sentence, below.

| Where they meet | Without SD-043 (today) | With SD-043 |
|---|---|---|
| Settings the job receives | `--setting` parameters, passed through by the launcher unchanged | The same, without the authors |
| `DATABRICKS_CLIENT_ID` | Set by the settings, so the launcher sets `DATABRICKS_AUTH_TYPE=pat` | SD-043 does not remove the name from the settings, so the same setting is needed |
| How secrets are read | The application's `bindings()` reads the ledger key from the scope with the SDK. In the venv it uses the handed credential, as the experiment showed | Batten reads its own keys through the bound source, with the same client and credential. SD-043 refuses environment names only for batten's own keys, not for the workspace credential |
| The jobs client and `jobs_task` | The host builds the client from `jobs_api` with a task factory that refuses. An application that passes `jobs_task` is refused at start, at once | Batten builds the jobs client itself, and its task factory refuses to create definitions, as SD-043 says. The name `jobs_task` is gone |
| The bootstrap workspace credential | The handed token in the child's environment | **SD-043 decision 5 says "In a job it is the compute's ambient identity". Under this record it is the launcher's handed token, in the child's environment. That sentence would change** |
| The workspace host | The child's `DATABRICKS_HOST` is the value the launcher took from the platform | SD-043 decision 12 compares the job's client host with the document. That host is the value the launcher handed over, so the comparison is as strong as on today's job |

## 7. Accepted records, sentence by sentence

The claim: the launcher runs in the platform's interpreter before the host starts, so no sentence
of ADR-024 or ADR-025 is **edited**. Some sentences are **read anew**. This section lists each
sentence that comes near the launcher, with the reading this record takes.

**ADR-024**
- **Decision 1:** "defined only for CPython 3.11 on Linux x86_64 with glibc 2.34 or later … The host
  refuses any other interpreter minor version." Unchanged. The child is 3.11.10 on glibc 2.35. On
  another machine the launcher stops first.
- **Decision 3:** "pip records that hash … (decision 4; checked with pip 24.0)". Unchanged. The job
  uses the job environment's pip 24.2, and the check passed with declared archive hashes.
- **Decision 4:** "The App installs exactly the declared install file." It speaks of the App. The
  launcher installs the same declared file, unchanged, from its folder. The experiments used a copy
  with absolute paths, so the unchanged-file install is unproven (section 12).
- **Decision 4:** "This holds only if the platform built the App from the declared file … The
  control is the deployment." Unchanged. In a job the launcher builds, and the control is the
  deployment together with the job definition.
- **Decision 5, "What is guaranteed":** unchanged, with the launcher in the platform's place.
- **Decision 6, read anew:** "Everything that starts from a deployment calls `admit`: the App, an
  embedding application, jobs and operator commands."
  - The launcher reads the install file from the deployed source, runs pip, and starts the job
    without calling `admit` itself.
  - This record reads it as the job's counterpart of the Apps build, which also installs
    `requirements.txt` without calling `admit`. The host it starts calls `admit` first.
  - The launcher imports no batten module and loads no deployment document.
  - **Accepting this record is accepting that reading.**
- **Decision 7:** "CI installs the Apps profile on Python 3.11 …". Unchanged. A launcher case is
  added beside it.
- **Consequences:** "ships the `requirements.txt` the preparation writes unchanged, and runs
  `python -P -m <module>`." Unchanged. The child's start line is exactly that.

**ADR-025**
- **Problem**, "serverless environment version 2 (Python 3.11.10, x86_64) is the only compute there
  that matches", and **decision 1**, "That covers serverless environment version 2 and the
  operator's Mac". **Read anew**:
  - The documentation now says version 2 machines may be aarch64. These sentences hold only on
    x86_64 machines.
  - This record does not answer that. It is the owner's open question on Linux aarch64 targets.
- **Decision 4:** "`databricks-apps`: the App …, an embedding application (`embedded`), `job` …"
  and "No setting, variable or document selects a profile; each entry point names its own."
  Unchanged.
  - The launcher selects no profile; the child's command checks its own.
  - `batten.hosting.databricks.entry_point` starts the application's entry, whose `job_main` checks
    `databricks-apps`.
- **Decision 5, "What each profile guarantees" for the operator, and the consequences on a venv in
  a serverless job.** Not touched. This record starts no operator command.
  - The experiments confirm the consequence's "made without pip", because `ensurepip` fails there.
  - Whether operator commands use a launcher like this one, and how the operator-environment
    sentence ("no platform builds it; the operator does") then reads, is for a later record, after
    the owner's answers on ADR-025.
- **The list of operator commands** (decision 4) is not touched.

**ADR-023 decision 4, read anew:** "A host-owned site directory would not narrow anything, since the
seeded installer lives in the same directory, and building a second environment at start would
install at start."
- That sentence names as a cost exactly the property the launcher has: a job installs at start.
- **Accepting this record is accepting that cost for jobs**, as the App pays it at its build.

**SD-037.**
- Rules 1, 3 and 4 hold:
  - the host is one Python process, the child;
  - the launcher serves nothing and starts no interpreter of another language;
  - the set installed is the lock, unchanged.
- Section 5, item 1 ("file hashes are checked when the install file is installed") fits: for jobs,
  the launcher is that installation.

## 8. Alternatives rejected

- **A jobs profile that admits the platform's packages, its pip, its `sys.path` and no `-P`.** It
  breaks the owner's rule that a host starts only from the hash-pinned lock and an application adds
  no packages. Hooks could import 114 unreviewed distributions.
- **Wheels in the job environment's `dependencies`**, which is what the guide says today. They
  install into the platform's interpreter, and the check refuses it: 380 reasons in the independent
  run.
- **The job only calls the App, and the App does the work.** This is closest to the owner's
  principle that execution belongs to the host. ADR-018 rejects it, in plain words:
  - An App's compute can stop, and a stopped App runs nothing, so the firing waits or is lost.
  - Databricks Jobs already provide schedules, queueing, retries, history and a run-as principal,
    so an App-side runner would duplicate them.
  - Work longer than the host's per-call limit (30 s on Databricks), and work that must run with
    nobody signed in, cannot run in the request path.

  It would also need the job to sign in to the App. Here, execution stays in the host: the child is
  the host, admitted like the App.
- **A folder of every locked wheel with `--no-index`.** Rejected by decision 3: a second source of
  packages.
- **A custom container on classic compute.** The operator cannot create clusters on the dev
  workspace, and the image would be built outside the lock.
- **uv instead of pip.** uv writes no archive hash into `direct_url.json` (ADR-024), so the declared
  wheels are refused.
- **A venv with pip, from `ensurepip`.** It fails on the machine. In 3.11 it would also seed a
  `setuptools` at another version than the locked one.
- **Batten installed into the platform's interpreter to launch itself.** It runs batten's code in the
  interpreter the check refuses.
- **Handing the token as a task parameter or in a file.** Anyone who can see the job reads its
  parameters, and a file outlives the process.
- **Handing it over a pipe.** Rejected in decision 4.
- **The principal's own OAuth secret in the child.** It needs a secret created for the App's
  principal and stored somewhere, where today none exists.
- **Clearing only the three platform entries from `PYTHONPATH`.** Any platform entry would be
  refused anyway.
- **`--entry-module`.** Rejected by decision 5.

## 9. Who can change what

| Who | Can change | Effect |
|---|---|---|
| Whoever can edit the job definition (`CAN_MANAGE`) | The task's file and parameters | Runs any code as the principal, as today. The launcher adds nothing |
| The App's principal (`CAN_MANAGE_RUN`) | The job's parameters on a run: function, inputs, run key | As today. It cannot edit the task |
| Whoever can write the deployed source folder | `launch.py`, the install file, the wheels | A changed `launch.py` runs first, with the run's token. `load` makes it visible only if it still starts the honest child. A changed install file or wheel is refused by its declared hash and the lock check. Nothing new: today such a writer can replace a wheel that the wheel task installs without a hash |
| Code that builds `DatabricksJobs` itself | The job's settings, through `declare` | Resets the job to what it writes, as editing the job definition does |
| The workspace's serverless network policy | Whether the package source is reachable | A start stops before any of the application runs |

## 10. Records that change

Each change is made in the pull request of the slice that builds it, with these sentences or close
to them.

**No sentence of ADR-024, ADR-025 or ADR-023 is edited.** Section 7 lists:
- **the two sentences this record reads anew:** ADR-024 decision 6 and ADR-023 decision 4;
- **ADR-025's "covers serverless environment version 2"**, which holds only on x86_64. That is a
  fact that belongs to the open aarch64 question, not a reading of this record.

**SD-043 (draft).** In decision 5, "In a job it is the compute's ambient identity" becomes "In a job
it is the run's token, handed by batten's launcher into the job process's environment (SD-044)".

**ADR-018 (proposed).** Replace the consequence that begins "The Databricks entry point exists"
with:

> The Databricks entry point exists (`batten-databricks job`) and extends admission: the
> application declares `jobs`/`schedules`, the host binds them with one service principal. It asks
> the workspace who it is signed in as and refuses, before it opens the database or records
> anything, unless that is the bound service principal. A person who runs the command or owns the
> job is refused, so the record never names a principal that did not act. The printed job
> definitions set `run_as` to that principal. On serverless compute a job starts through batten's
> launcher (SD-044). The launcher builds a venv from the declared install file at each start and
> starts the job in it with `python -P`, so the job passes the same start check as the App. The
> 2026-12-15 serverless run predates the check that compares the whole installed environment.

Add a consequence:

> A firing that stops before the host starts is lost and not repeated, because `max_retries: 0`
> with `disable_auto_optimization: true` keeps every run to one attempt and nothing of the
> application ran. Such stops are a machine the lock does not list, an unreachable package source,
> or a platform abort. `catch_up` does not recover it.

**Jobs guide (`docs/helix/guide/developer/jobs.md`).**

- **The Databricks backend** (lines 102-113). After the `declare` example, add:

  > On the Databricks host, job definitions come only from `batten-databricks job-definitions`.
  > The host never writes one. Code that calls `declare` with a task of its own replaces the
  > launcher, and the job then no longer starts in the locked environment.

- **Lines 133-134.** Replace "prints the job definitions (python wheel task `batten-databricks`)"
  with:

  > prints the job definitions: a Python script task that runs the deployment's `launch.py` on
  > serverless environment version 2, with `max_retries: 0` and `disable_auto_optimization: true`

- **Lines 157-159.** Replace the second sentence of that item with:

  > The launcher installs your wheel from the deployed source with the rest of the declared install
  > file and starts your console script in that environment, after checking that it belongs to
  > the declared application wheel. The task template may set only `timeout_seconds`,
  > `email_notifications`, `webhook_notifications`, `notification_settings` and `health`.

  Also replace the bullet that requires `jobs_task` with:

  > A release that declares jobs needs `jobs_api` in its bindings. Do not pass `jobs_task`: the host
  > refuses it, because job definitions come only from `job-definitions`.

  Remove `jobs_task=...` from the example above it.

- **"What the job's compute needs".** Add:

  > A job starts through batten's launcher. It builds a virtual environment from the declared
  > install file at every start (about 20 seconds) and starts the job in it, as the App starts. It
  > installs from the same package source as the App, so the job's compute must reach that index or
  > mirror. A workspace with restricted outbound access needs the same allowance for serverless job
  > compute. The launcher hands the run's own sign-in to the job process in its environment, never
  > in parameters. On a machine whose architecture the lock does not list, it stops before anything
  > of your application runs and says why. The job keeps the machine's `PATH`. Batten promises no
  > executable there.

- **"Who a job runs as".** Add:

  > Read the App principal's role rules first: workspace settings, Identity and access, Service
  > principals, Permissions. If you hold the manager role on it (on the dev workspace on
  > 2026-12-25 the App's creator did), grant yourself the user role, keeping the existing rules.
  > Otherwise ask whoever holds the manager role, or an account admin. Do not grant it to the
  > workspace `users` group. Deploy the source to a folder of its own, outside any person's home,
  > and give the principal `CAN_READ` on it. The job reads the launcher and the wheels from there
  > as the principal.

- **Limits.** Replace the 2026-12-15 item with what the independent run of the built slices shows.
  Add:

  > Serverless compute does not promise a CPU architecture. A run on a machine the lock does not
  > list stops before the job starts.

  Add:

  > Each run pays about 22 seconds before the job starts, plus the platform's own start, which was
  > not measured. With `max_concurrent_runs` at 1, runs
  > started together wait for each other, so a firing that starts several runs stretches by that
  > much per run.

**`docs/SERVICES.md`, jobs row.** Only after an independent run of the built slices.

**ROADMAP.** "A declared job in the locked environment on serverless", listed as not built, until it
runs.

## 11. Slices, order and size

1. **The launcher and its pin.** About 120 lines of code and 150 of tests.
   - `_job_launch.py` with the interface of decision 2;
   - preparation writes `launch.py` and declares `launcher`;
   - `load` compares it;
   - a CI case beside `scripts/apps_profile.py`, reusing its install, with a stand-in sign-in.
2. **The printed definition, the entry module and the only writer.** About 130 lines of code and 150
   of tests.
   - `job-definitions` prints the script task, the version 2 environment, the retry settings and the
     launcher parameters;
   - the task template becomes an allow-list;
   - `batten.hosting.databricks.entry_point`, with its refusal of a distribution other than the
     declared application's;
   - the host's jobs backend gets a refusing task factory;
   - `jobs_task` is refused at start, and the job command's requirement of it goes;
   - tests in `test_databricks_embedded_jobs.py` and `test_databricks_jobs_deployment.py`, and the
     eight test modules that pass `jobs_task`;
   - **the application's change, in the same slice:** drop `jobs_task` from the bindings, in the
     guide's example, in the tests and in the probe application of pull request 330's branch. An
     application outside the tree makes the same one-line change.
3. **The workspace stage.** About 100 lines.
   - `scripts/workspace_host.py embedded-job` uses the printed definitions unchanged and grants
     `CAN_READ` on the folder;
   - the user-role step is documented;
   - ADR-018's text and the guide are applied here.
4. **An independent run** from the pushed head.
   - Covers the stock and embedded paths, started by hand, by the App, by the schedule and by another
     job.
   - Then `SERVICES.md`.
Slices 1 and 2 are independent. Slice 3 needs both.

## 12. What remains unproven

- **The token.** Its lifetime, and what a model call and a new database connection do after it
  **[pending, experiment 3]**.
- **A refreshing handover** **[pending, experiment 3]**.
- **Who starts the run.** A run started by the App through batten's jobs path, one fired by the
  schedule, and one started by another job's child **[pending, experiment 3]**.
- **The unchanged install file.** Installing the declared `requirements.txt` from its own folder. The
  experiments used a copy with absolute paths.
- **The launcher pieces.** `launch.py`, its check in `load`, and `batten.hosting.databricks.entry_point`
  with its application check. The experiments used `-c`.
- **The audit record.** It was not read back after the successful run.
- **Restricted egress.** A workspace whose serverless network policy restricts outbound access, with
  an allowance or a mirror.
- **aarch64.** Behaviour on an aarch64 machine with both retry fields set. None landed there.
- **Another operator.** The user role on an App's principal for someone who did not create the App.
- **psycopg's OpenSSL abort.** SD-035 records that serverless jobs aborted intermittently on an
  OpenSSL self-test inside psycopg's binary build, about half of them, at random. Neither experiment
  hit it. Whether the venv changes it is unknown. Under at-most-once such an abort fails the run:
  - before the host starts, it is a lost firing (decision 8);
  - after effects began, it is an interrupted run (ADR-018 decision 5).
- **A real worker.** A real worker in a job, instead of the stand-in.

## 13. The owner's question

**On serverless job compute, does a declared job start through batten's launcher, which builds the
locked environment at each start?**
- The launcher is batten's stdlib file, pinned in the deployment.
- Before each run it builds a venv from the declared install file, from the App's package source,
  with every hash required.
- It starts the unchanged host in it with `python -P`.

Accepting this record is accepting two readings of accepted sentences:
- **ADR-024 decision 6.** The launcher is the job's counterpart of the Apps build. It does not call
  `admit`; the host it starts does.
- **ADR-023 decision 4.** A job installs at start, which that decision named as a cost.

**Open with the owner, not asked here:**
- **Linux aarch64 in the locks.** Until they list it, a run on such a machine stops before the host,
  and a scheduled firing is lost (decision 8). If they do, the launcher installs that target.
- **Operator commands in a job.** The applications' own step launchers duplicate this mechanism. A
  later record settles them after the owner's answers on ADR-025.

**Not part of this acceptance:** the two ADR-025 sentences that section 7 names.
- "Covers serverless environment version 2" waits on the aarch64 question.
- The operator-environment sentence waits on the later record for operator commands.

**Design decisions, stated with their risks above:**
- the package source (decision 3);
- the platform SDK import and the unpinned trust base (decision 2);
- the token handover in the environment (decision 4);
- the documented operator step (decision 7);
- `--entry-point` kept (decision 5);
- `job-definitions` as the only writer, and the refusal of `jobs_task` (decision 6);
- the entry point's refusal of any distribution but the declared application's (decision 5).
