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

The decisions in section 4 are of two kinds, and each is marked:
- **Coordinator's decision.** The coordinator of this work took it from the owner's stated rules.
  It is not the owner's own answer, and he can change it.
- **Design.** It follows from the experiments and the checks that exist.

Two questions are the owner's and are not presumed here: whether batten's locks may list the ARM
builds of the same packages, and the list of operator commands in ADR-025.

## 1. The question

An application declares jobs and schedules. The host binds them to Databricks Jobs, and
`job-definitions` prints one Databricks job for each (ADR-018). Every process that starts from a
deployment checks the installed environment against the `databricks-apps` lock before it does
anything else. That covers the App, an embedding application and a job ([ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md)
decision 6).

The App passes that check, because the Apps platform builds it a clean environment from the
declared `requirements.txt` and starts it with `python -P`. A job on serverless compute does not
pass. Its wheel task runs inside the platform's own interpreter:
- 114 platform packages (environment version 2's list);
- another pip;
- the platform's shell on `sys.path`;
- no `-P`.

The question: what is the smallest design in which a declared job runs in exactly the locked
environment on serverless job compute? No lock may be widened, and the start check may not be
weakened.

## 2. What happens today

- **The definitions.** `job-definitions` prints a `python_wheel_task`
  (`packages/batten-local/src/batten/hosting/databricks/_job.py:165-203`):
  - package `novirhyza-batten-local` with entry `batten-databricks job`, or the application's
    `--entry-point PACKAGE:NAME`;
  - the approved non-secret settings as `--setting=NAME=VALUE` parameters (`_job_settings.py:45-63`);
  - `run_as` set to the host document's `runAs` principal (`__main__.py:276`);
  - no `environments`, and no retry settings.
- **The job command.** It calls `admit` first (`_job_command.py:131`). `admit` compares what is
  installed with the lock and the declared wheels, and requires `-P` and a `sys.path` that holds
  only the standard library and the environment's `site-packages` (`_lock.py:99-125, 254-286,
  429-464`). The principal check comes after it (`_job_command.py:144`).
- **The independent run of the stock path** (dev workspace, 2026-12-25). The start check refused
  both runs with 380 reasons:
  - 128 platform distributions "locked absent";
  - 39 installed twice;
  - 42 files that differ from their `RECORD`;
  - about 20 distributions with no `RECORD`;
  - about 120 files claimed by two distributions;
  - 11 `sys.path` entries outside the allowed ones;
  - no `-P`.

  The reason appears only in the run's output logs. The run state says only "Workload failed".
- **The jobs guide's 2026-12-15 line** (`docs/helix/guide/developer/jobs.md:295-298`) records a
  serverless run from before any installed-environment check existed:
  - the lock comparison arrived on 2026-12-23 (#290);
  - `-P` and `sys.path` arrived the same day (#295);
  - jobs were brought under `admit` by ADR-024 on 2026-12-24.

  That run therefore shows nothing about today's check.
- **No record says how a job's environment is built.** ADR-025 describes a venv in a serverless job,
  but only for operator commands. Nothing builds it today.

## 3. What the experiments showed

Two experiments on the dev workspace, 2026-12-25, eight runs in all. Every run was on x86_64 with
Python 3.11.10, serverless environment version 2, `max_retries: 0` and
`disable_auto_optimization: true`. The launcher was a `spark_python_task` file with no
dependencies of its own.

**The environment.**
- `/usr/bin/python3.11` is on the machine. The job's own environment is a venv of it.
- `python -m venv` fails in `ensurepip`, with no further text. `--without-pip` works in 0.1 s.
- The job environment's pip 24.2, run as `python -m pip --python VENV install --require-hashes
  --only-binary :all: -r FILE`, installs into the venv. The venv then has no pip. The lock allows
  that, because tooling entries may be absent.
- **Install time.** The whole hashed install took 20.0 to 23.3 s from the package index that the
  serverless environment is configured with.
- **A folder-only install failed.** With `--no-index`, pip stopped at the first locked package
  (`annotated-doc==0.0.7`), because the folder held only batten's five wheels.
- **The install file was a copy.** The experiments installed a copy of the declared
  `requirements.txt` with absolute workspace paths for the five wheels.

**The start check.**
- With the venv and `-P` but the inherited `PYTHONPATH`, four refusals were left: three platform
  `sys.path` entries, and the platform's `databricks` package directory shadowing the SDK's.
- With `PYTHONPATH`, `PYTHONHOME` and `PYTHONSTARTUP` removed from the child's environment, **the
  start check passed**. That covers `-P`, the locked versions, the `RECORD` digests and the
  declared wheels' archive hashes. So pip 24.2 records the archive hash as pip 24.0 does.

**The sign-in.**
- Inside the venv, with nothing handed over, the SDK fails: "default auth: runtime: … cannot
  configure default credentials". The platform's runtime sign-in lives in modules that are only in
  the platform's interpreter.
- **The handover that worked.** The launcher built `WorkspaceClient()` in the platform's
  interpreter, where the sign-in type is `runtime`. It took the host from the client's config and
  the bearer token from `config.authenticate()`. It put `DATABRICKS_HOST` and `DATABRICKS_TOKEN`
  into the child's environment only. In the child, `current_user.me()` named the service principal,
  with sign-in type `pat`.
- **A second conflict.** The job's settings put `DATABRICKS_CLIENT_ID` into the environment. With a
  token also present, the SDK refuses: "more than one authorization method configured: oauth and
  pat". Setting `DATABRICKS_AUTH_TYPE=pat` in the child removes the conflict.
- The token is not a JWT, so its lifetime cannot be read from it.

**As the App's service principal.**
- These steps passed: the principal check, the database login as the principal, the ledger key
  read from the secret scope as the principal, and the permission ledger. The ledger first answered
  `permission_pending`, the documented first-run refusal. The request was approved and the next run
  passed it.
- The declared function's body ran ("ran as service-principal:<application id> (batch)"). The entry
  point reported `{"status": "succeeded", "code": null}`.
- The run state was `FAILED`, only because the launcher ended with `sys.exit(0)`. The job runtime
  reports even exit 0 as a failure.
- **Time.** About 22 s until the launcher was ready, and 34 to 38 s for the whole task. The
  platform's own environment start is not counted.

**The right to run as the principal.**
- The App's principal had one role rule: `servicePrincipal.manager`, held by the operator who
  created the App, as its creator.
- That operator granted themself `servicePrincipal.user` through the workspace's access-control
  rule-set endpoint. The update replaces the whole rule set, so the existing rule was sent back with
  it. No admin was needed.
- With `run_as` set, the principal could not read the launcher from the operator's workspace folder.
  It needed `CAN_READ` on that folder.

**The documentation** (read 2026-12-25):
- Serverless compute does not guarantee a CPU architecture, and the architecture can change
  between runs.
- Only `disable_auto_optimization: true` guarantees that a task runs at most once.
- `max_retries: 0` is the default. The independent run found it is stored and read back only when
  `disable_auto_optimization` is also sent.
- Creating a virtual environment, or running a second interpreter, inside a serverless task is not
  documented either way.
- The creator of a service principal holds the manager role on it. A manager must grant themself
  the user role. The documentation does not say who holds roles on an App's principal, or whether
  that principal may be a job's "run as".

## 4. Decisions

### Decision 1. A launcher task builds the locked environment for each run (design)

The job's task is a `spark_python_task` whose file is batten's launcher. On every run, in the
platform's interpreter, the launcher:
1. builds a venv without pip from the machine's Python 3.11;
2. installs the declared install file into it, with hashes required;
3. starts the job command in that venv as a child process, with `python -P` and without the
   platform's `PYTHONPATH`.

The child is the whole host. `admit`, the principal check, the bindings and the run are unchanged,
and the start check is exactly as strict as in the App.

A serverless machine keeps nothing between runs, so the environment is built per run. That costs
about 22 s and depends on the package source (decision 3).

### Decision 2. The launcher is a stdlib file written by preparation and pinned in the host document (coordinator's decision)

- **The code.** The launcher's source is a module of `novirhyza-batten-local`. Its own code uses
  only the standard library. For the sign-in (decision 4) it imports the platform's own
  `databricks.sdk`, in the platform's interpreter, as today's wheel task already does.
- **Pinning.** `prepare_databricks_app.py` copies the module, byte for byte, into the deployment
  folder as `launch.py`. It declares it in the host document as `launcher: {path, sha256}`, so the
  environment digest pins it.
- **Parameters.** The file is the same for every deployment of one batten release. What is
  particular to a deployment comes as task parameters from `job-definitions`: the source folder, the
  install file and its SHA-256, the lock's targets, and the module to start.
- **What verifies it.** In the child, `load` refuses a deployment whose `launch.py` differs from the
  declaration. CI runs the launcher, with a stand-in for the sign-in, against a fabricated
  deployment on Linux x86_64 and Python 3.11. It shows:
  - the child passes `admit`;
  - the launcher refuses a changed install file and an unlisted target;
  - a package added to the base interpreter does not reach the venv.
- **What nothing can verify** is that a job ran this launcher at all. That is the same as today:
  whoever can edit the job definition can point the task at any file and run it as the job's
  principal. ADR-024 decision 4 already makes the deployment the control, not a check inside the
  process. The launcher gives that person nothing they lack today.

### Decision 3. The launcher installs from the same package source as the App, with hashes required (coordinator's decision)

The rule is one source of packages per installation: where the App can install from, the job can.
- The launcher runs pip with the job environment's configured index. That is the package index, or
  the default repository a workspace admin has set for serverless.
- Batten's wheels and the application's come from the deployed source folder, as in the App.
- Every line carries its hashes, and `--only-binary :all:` is set, so the source cannot change what
  is installed and nothing runs code at install time.

**What this costs.**
- Every run depends on that source being reachable. If the index is unreachable, the run stops
  before any of the application runs. A scheduled firing stopped that way is lost (decision 8).
- A workspace with restricted outbound access needs the same allowance, or the same mirror, that
  the App needs. It needs it on serverless job compute's network policy, which is set separately
  from the App's.

**Not chosen:** a folder of every locked wheel, installed with `--no-index`. It would remove the
dependency on the index for each run. But it is a second source beside the App's, it holds the 61
locked wheels for each target, and it must be refreshed with every lock change.

### Decision 4. The sign-in reaches the job process from the launcher (design)

- **The flow.** In the platform's interpreter the launcher builds `WorkspaceClient()` (sign-in type
  `runtime`). It takes the workspace host and a bearer token, and puts three values into the
  child's environment and nowhere else: `DATABRICKS_HOST`, `DATABRICKS_TOKEN` and
  `DATABRICKS_AUTH_TYPE=pat`. The values are not printed, not written to a file, and not on the
  command line. They are not in the job's parameters either, so people who can see the job cannot
  read them.
- **Why the type is set explicitly.** The job's settings also put `DATABRICKS_CLIENT_ID` into the
  environment, and the SDK refuses two sign-in methods.

**Why this is acceptable.**
- **What the credential can do.** Everything the job's `run_as` principal can do through the
  workspace API. That is the same credential the platform's runtime sign-in gives any code in
  today's wheel task. The handover neither narrows nor widens it.
- **Who can read it on the machine.**
  - The child process, through its environment.
  - The launcher, in memory.
  - Any process running as the same operating-system user, through `/proc/<pid>/environ`.
  - The documentation says nothing about who else runs on a serverless machine. Nothing beyond the
    run's own processes was seen.
- **Whether application code can read it.** Yes. Hooks and the application's entry point run in
  the child process and can read `os.environ`. That is no new reach: in today's wheel task, the
  same code can build a `WorkspaceClient()` and call `config.authenticate()`.
- **How long it lives.** Not known; the token is not a JWT.
  **[Pending, experiment 3: the token's lifetime on an 80-minute run, and whether the entry point
  is refused after it expires.]**
- **A handover that refreshes.** The SDK has a loopback metadata-service sign-in: the launcher would
  serve fresh tokens on a local address, and the child would ask it when its token runs out.
  **[Pending, experiment 3: whether the locked `databricks-sdk` 0.173.0 has the metadata-service
  sign-in, whether it works from the venv against a server in the launcher, and what a process on
  the machine needs to read a token from it.]** If it works and the plain token cannot outlive a
  run, the record takes the refreshing handover and says who can ask the loopback server.
- **Who starts the run.** **[Pending, experiment 3: a run started by the App through batten's jobs
  path (the principal's `CAN_MANAGE_RUN`), and a run fired by the schedule. Both through the
  launcher, both as the App's principal.]**

### Decision 5. The child's start line (design)

- **Command.** `<venv>/bin/python -P -m <module> <the job's arguments>`, run in a fresh temporary
  working directory.
  - **Stock path:** `<module>` is `batten.hosting.databricks job`.
  - **Embedded application:** it is the application's job module (for example `my_app.job`), which
    calls `embedded.job_main(bindings)` when it is run as `__main__`.
- **Why `-m`.** This matches ADR-024's consequence "runs `python -P -m <module>`". A console script
  would put its own folder on `sys.path` (ADR-025).
- **Environment.** The launcher's environment, with three changes:
  - `PYTHONPATH`, `PYTHONHOME` and `PYTHONSTARTUP` removed;
  - the three sign-in values of decision 4 added;
  - nothing else changed.
- **Not chosen:** `python -I`. It ignores every `PYTHON*` variable and also implies safe path, so
  clearing the variables would be redundant. It is stricter, but it differs from ADR-024's start
  line and has not run.

### Decision 6. The printed definition (design)

`job-definitions` prints, for each job and schedule:
- a `spark_python_task` whose `python_file` is the deployment's `launch.py`. Its parameters are the
  launcher's own (decision 2), then `--`, then today's job arguments unchanged: bundle, deployment,
  `--function`, `--inputs`, `--run-key`, `--run-id`, `--started-by`, `--issued-at` and the
  `--setting` values;
- an `environments` entry with `environment_version: "2"` and no dependencies, and the task's
  `environment_key`;
- `max_retries: 0` and `disable_auto_optimization: true` on the task;
- `run_as` as today.

`--entry-point PACKAGE:NAME` becomes `--entry-module MODULE`. Environment version 2 is the only
supported one with Python 3.11, and its support ends on 2027-11-21.

### Decision 7. The right to run as the App's principal is a documented operator step (coordinator's decision)

No operator command is added.
- **The user role.** The operator who creates the App holds `servicePrincipal.manager` on its
  principal, as its creator, and grants themself `servicePrincipal.user`. That can be done in the
  workspace settings (Identity and access, Service principals, Permissions) or with the
  access-control rule-set endpoint, sending the existing rules back. Another operator needs a
  manager (the App's creator, or an account admin) to grant it. Do not grant it to the workspace
  `users` group.
- **Reading the folder.** The principal gets `CAN_READ` on the workspace folder that holds the
  deployed source (the launcher, the install file and the wheels).
- **Starting the job.** The principal holds `CAN_MANAGE_RUN` on each job it starts. The guide
  already says so.

Batten's design does not tie the job's identity to the App's principal. `runAs` is the one
`service-principal:` identity in the host document (`_deployment.py:464-476`). Another principal
would also need its own database role, read access to the scope and the folder grant. Nothing in
batten provisions those.

### Decision 8. The CPU architecture: what the launcher does in each case (design; the lock question is the owner's)

Before it creates anything, the launcher compares the machine (`sys.platform`,
`platform.machine()`, Python major and minor) with the lock's targets, which come as a parameter.
- **The lock lists the machine's target.** The launcher installs it. The install file carries every
  locked hash for every target, so pip picks the matching wheels.
- **It does not.** The launcher stops before it creates the venv or starts any of the application.
  The reason is plain: "this machine is linux-aarch64-py3.11; the lock lists only
  linux-x86_64-py3.11; nothing of the application ran". The task fails, and the reason is in the
  run's output.

All eight experiment runs, and 51 of 51 earlier first attempts with retries ruled out, landed on
x86_64. The documentation promises no architecture.

**What a stopped start means for a schedule.**
- Under ADR-018 decision 5 a run is at most once, and `disable_auto_optimization: true` is what
  keeps the platform from repeating it. A firing that stops in the launcher is therefore not retried.
- Nothing of the application ran, so no ledger entry, audit record or effect exists. The firing is
  simply lost, and the next one comes at its time.
- It is visible only as a failed run whose output names the reason.
- A repeat would be safe in this one case, because nothing ran. But the platform cannot be told to
  repeat only a launcher stop. Its retries also repeat a run that failed after effects.
- If the owner lets the locks list the ARM builds, this case disappears, and so does the
  architecture's part in the platform's choice.

### Decision 9. The launcher ends without `sys.exit` (design)

- When the child exits 0, the launcher returns normally.
- When the child exits non-zero, or the launcher stops itself, it raises an exception that names
  the reason and the child's exit code. The job runtime reports even `SystemExit(0)` as a failure.
- The child's own output passes through unchanged.

### Out of scope

`node` for a prepared worker (coordinator's decision). SD-037 bars Node from hosts in any case.

## 5. What each process does after the change

**The launcher**, in the platform's interpreter, in this order:
1. Compare the machine with the lock's targets (decision 8).
2. Hash the install file in the source folder and compare it with the parameter.
3. `python3.11 -m venv --without-pip <tmp>/batten-venv`.
4. Run `python -m pip --python <venv>/bin/python install --require-hashes --only-binary :all:
   --no-deps -r requirements.txt`, with the source folder as the working directory. The declared
   file's `./wheels/` lines then resolve as they do in the App, and the file is installed unchanged.
5. Get the host and token (decision 4).
6. Start the child (decision 5), wait for it, and end (decision 9).

**The child** runs today's job command unchanged: `apply`, `admit`, the run request,
`check_entry`, the principal check, `bindings()`, then `execute_job`. The only addition is that
`load` compares `launch.py` with its declaration.

**The application's code** changes in one place: its job module runs `main()` when it is run as
`__main__`.

## 6. With and without SD-043

SD-043 (draft, not accepted) moves the model, the secrets source and the jobs client into the
approved documents. This record depends on none of that and contradicts none of it.

| Where they meet | Without SD-043 (today) | With SD-043 |
|---|---|---|
| Settings the job receives | `--setting` parameters, passed through by the launcher unchanged | The same, without the authors |
| `DATABRICKS_CLIENT_ID` | Set by the settings, so the launcher pins `DATABRICKS_AUTH_TYPE=pat` | SD-043 does not remove the name from the settings, so the same pin is needed |
| How secrets are read | The application's `bindings()` reads the ledger key from the scope with the SDK. In the venv that uses the handed credential, as the experiment showed | Batten reads its own keys through the bound source with the same client and the same credential |
| The workspace host | The child's `DATABRICKS_HOST` is the value the launcher took from the platform | SD-043 decision 12 compares the job's client host with the document. That client's host is the value the launcher handed over, so the comparison is as strong as on today's job |

## 7. Accepted records, sentence by sentence

The claim to check: the launcher runs in the platform's interpreter before the host starts, so no
sentence of ADR-024 or ADR-025 changes. Each sentence that comes near the launcher is listed here,
with the reading this record takes.

**ADR-024**
- **Decision 1:** "defined only for CPython 3.11 on Linux x86_64 with glibc 2.34 or later … The host
  refuses any other interpreter minor version." Unchanged. The child is Python 3.11.10 on glibc
  2.35. On another machine the launcher stops first (decision 8).
- **Decision 3:** "pip records that hash … (decision 4; checked with pip 24.0)". Unchanged. The job
  uses the job environment's pip 24.2, and the check passed with declared archive hashes.
- **Decision 4:** "The App installs exactly the declared install file." It speaks of the App. The
  launcher installs the same declared file, unchanged, from the source folder. The experiments
  installed a copy with absolute paths. Installing the unchanged file is unproven (section 12).
- **Decision 4:** "This holds only if the platform built the App from the declared file … The
  control is the deployment." Unchanged. In a job, the launcher does the building. The control is
  still the deployment, together with the job definition.
- **Decision 5**, "What is guaranteed. If the App was built from the declared install file …".
  Unchanged, with the launcher in the platform's place.
- **Decision 6:** "Everything that starts from a deployment calls `admit`: the App, an embedding
  application, jobs and operator commands." **This is the nearest sentence.**
  - The launcher reads the install file from the deployed source, runs pip and starts the job. It
    does not call `admit`.
  - This record reads the launcher as the job's counterpart of the Apps build. The Apps build also
    reads `requirements.txt` and installs it without calling `admit`, and the job that starts after
    it still calls `admit` first.
  - The launcher imports no batten module and loads no deployment document.
  - If the owner reads "starts from a deployment" to include the launcher, the sentence's meaning
    is touched. That is his to decide.
- **Decision 7:** "CI installs the Apps profile on Python 3.11 …". Unchanged. A launcher case is
  added beside it.
- **Consequences:** "ships the `requirements.txt` the preparation writes unchanged, and runs
  `python -P -m <module>`." Unchanged. The child's start line is exactly that.

**ADR-025**
- **Problem:** "serverless environment version 2 (Python 3.11.10, x86_64) is the only compute there
  that matches."
- **Decision 1:** "That covers serverless environment version 2 and the operator's Mac."
- Both sentences are unchanged by this record. The documentation now says that version 2 machines
  may also be aarch64, so "covers" holds only on x86_64 machines. That is the owner's open
  architecture question, and this record makes it visible rather than answering it.
- **Decision 4:** "`databricks-apps`: the App …, an embedding application (`embedded`), `job` …"
  and "No setting, variable or document selects a profile; each entry point names its own."
  Unchanged. The launcher selects no profile. The child's `job` checks `databricks-apps`.
- **Decision 5:** "Operator commands run as `python -P -m batten.hosting.databricks <command>`."
  Not touched. The launcher is not an operator command, and decision 7 adds no command.
- **Consequences:** "on serverless environment version 2, the same file installed into a venv made
  without pip" and "in a serverless job whose venv is the operator's install file". Unchanged. The
  experiments confirm that "without pip" is needed, because `ensurepip` fails there. Whether
  operator commands in a job should use the same launcher is not decided here. It meets the owner's
  open question on ADR-025's command list.

**Other accepted records, near the launcher**
- **ADR-023 decision 4:** "A host-owned site directory would not narrow anything, since the seeded
  installer lives in the same directory, and building a second environment at start would install
  at start."
  - That sentence rejects an alternative for the App.
  - The launcher does build an environment at each job start, outside the host and before it.
  - The rejected alternative was about the host building its own directory beside a platform-built
    one. The launcher builds the only environment the job has, as the Apps build does for the App.
  - **The meaning is touched in spirit, so the owner should see it.**
- **SD-037 rule 1:** "A Batten host is one Python process. This holds for every host: the local
  host, the Databricks hosts and their jobs."
  - The host is still one Python process: the child.
  - The launcher is a parent process in the platform's interpreter. It runs no batten module and
    serves nothing.
  - Rule 3, "no interpreter of another language", holds.
  - Rule 4, "Nothing adds to it at start", holds: the set installed is the lock, unchanged.

## 8. Alternatives rejected

- **A jobs profile that admits the platform's packages, its pip, its `sys.path` and no `-P`.** It
  breaks the owner's rule that a host starts only from the hash-pinned lock and an application adds
  no packages. Hooks could import 114 unreviewed distributions.
- **Wheels in the job environment's `dependencies`**, which is what the guide says today. They
  install into the platform's interpreter, and the check refuses it (380 reasons in the independent
  run).
- **The job only calls the App, and the App does the work.** This is closest to the owner's
  principle that execution belongs to the host. ADR-018 rejects it, in plain words:
  - App compute can stop, and a stopped App runs nothing, so the firing waits or is lost.
  - Databricks Jobs already provide schedules, queueing, retries, history and a run-as principal,
    and an App-side runner would duplicate them.
  - Work longer than the host's per-call time limit (30 s on Databricks), and work that must run
    with nobody signed in, cannot run in the request path.

  It would also need the job to sign in to the App as the principal. The design here keeps
  execution in the host: the child is the host, admitted like the App.
- **A folder of every locked wheel with `--no-index`.** Rejected by decision 3 (a second source of
  packages).
- **A custom container on classic compute.** The operator cannot create clusters on the dev
  workspace, and the image would be built outside the lock.
- **uv instead of pip.** uv writes no archive hash into `direct_url.json` (ADR-024), so the
  declared wheels are refused.
- **A venv with pip, from `ensurepip`.** It fails on the machine. In 3.11 it would also seed a
  `setuptools` at another version than the locked one.
- **Batten installed into the platform's interpreter to launch itself.** It runs batten's code in
  the interpreter the check refuses. A stdlib file pinned by the digest is enough.
- **Handing the token as a task parameter or in a file.** Anyone who can see the job reads its
  parameters, and a file outlives the process.
- **The principal's own OAuth secret in the child.** It needs a secret created for the App's
  principal and stored somewhere, where today none exists.
- **Clearing only the three platform entries from `PYTHONPATH`.** Any platform entry would be
  refused anyway, and clearing all of it is simpler to state and to check.
- **A new operator command that grants the user role.** Rejected by decision 7.

## 9. Who can change what

| Who | Can change | Effect |
|---|---|---|
| Whoever can edit the job definition (`CAN_MANAGE`) | The task's file and parameters | Runs any code as the principal, as today. The launcher adds nothing |
| The App's principal (`CAN_MANAGE_RUN`) | The job's parameters on a run: function, inputs, run key | As today. It cannot edit the task |
| Whoever can write the deployed source folder | `launch.py`, the install file, the wheels | Refused at start by `load` (the launcher's and the install file's declared hashes) and by the lock check. As today for the install file |
| The workspace's serverless network policy | Whether the package source is reachable | A run stops before any of the application runs |

## 10. Records that change

Each change is made in the pull request of the slice that builds it, with these sentences or close
to them.

**No sentence of ADR-024 or ADR-025 is edited.** Section 7 lists the sentences the owner should
read.

**ADR-018 (proposed).** Replace the consequence that begins "The Databricks entry point exists"
with:

> The Databricks entry point exists (`batten-databricks job`) and extends admission: the
> application declares `jobs`/`schedules`, the host binds them with one service principal. It asks
> the workspace who it is signed in as and refuses, before it opens the database or records
> anything, unless that is the bound service principal. A person who runs the command or owns the
> job is refused, so the record never names a principal that did not act. The printed job
> definitions set `run_as` to that principal. On serverless compute a job starts through batten's
> launcher (SD-044). The launcher builds a venv from the declared install file for each run and
> starts the job command in it with `python -P`, so the job passes the same start check as the
> App. The 2026-12-15 serverless run predates that check.

Add a consequence:

> A firing that stops before the job command starts is lost: the launcher found no locked target
> for the machine, or the package source was unreachable. It is not retried, because
> `disable_auto_optimization` keeps every run to at most one, and nothing of the application ran.

**Jobs guide (`docs/helix/guide/developer/jobs.md`).**
- **Lines 133-134.** Replace "prints the job definitions (python wheel task `batten-databricks`)"
  with:

  > prints the job definitions: a Python script task that runs the deployment's `launch.py` on
  > serverless environment version 2, with `max_retries: 0` and `disable_auto_optimization: true`

- **Lines 157-159.** Replace the second sentence of that item with:

  > Print the definitions with `batten-databricks job-definitions ... --entry-module my_app.job`.
  > The launcher installs your wheel from the deployed source with the rest of the declared install
  > file and starts `python -P -m my_app.job`, so the module must call `main()` when it is run as
  > `__main__`.

- **"What the job's compute needs".** Add:

  > A job starts through batten's launcher. It builds a virtual environment from the declared
  > install file on every run (about 20 seconds) and starts the job in it, as the App starts. It
  > installs from the same package source as the App, so the job's compute must reach that index or
  > mirror. A workspace with restricted outbound access needs the same allowance for serverless job
  > compute. The launcher hands the run's own sign-in to the job process in its environment, never
  > in parameters. On a machine whose architecture the lock does not list, it stops before anything
  > of your application runs and says why.

- **"Who a job runs as".** Add:

  > If you created the App, you hold the manager role on its service principal and can grant
  > yourself the user role: workspace settings, Identity and access, Service principals,
  > Permissions. Otherwise ask the App's creator or an account admin. Do not grant it to the
  > workspace `users` group. Give the principal `CAN_READ` on the workspace folder of the deployed
  > source, because the job reads the launcher and the wheels from there as the principal.

- **Limits.** Replace the 2026-12-15 item with what the independent run of the built slice shows.
  Add the architecture limit:

  > Serverless compute does not promise a CPU architecture. A run on a machine the lock does not
  > list stops before the job starts.

**`docs/SERVICES.md`, jobs row.** Only after an independent run of the built slices.

**ROADMAP.** "A declared job in the locked environment on serverless", listed as not built, until
it runs.

## 11. Slices, order and size

1. **The launcher and its pin** (about 120 lines of code, 150 of tests):
   - `_job_launch.py` in the standard library;
   - preparation writes `launch.py` and declares `launcher`;
   - `load` compares it;
   - a CI case beside `scripts/apps_profile.py`, with a stand-in sign-in: the child passes `admit`,
     and a changed install file, an unlisted target and an extra base package are refused.
2. **The printed definition** (about 60 lines, 80 of tests): `job-definitions` prints the script
   task, the version 2 environment, the retry settings and the launcher parameters, with
   `--entry-module` replacing `--entry-point`.
3. **The workspace stage** (about 100 lines): `scripts/workspace_host.py embedded-job` uses the
   printed definitions unchanged, grants `CAN_READ` on the folder, and documents the user-role step.
   ADR-018's text and the guide are applied here.
4. **An independent run** from the pushed head: the stock path and the embedded path; started by
   hand, by the App and by the schedule; then `SERVICES.md`.

Slices 1 and 2 are independent. Slice 3 needs both.

## 12. What remains unproven

- **The token.** Its lifetime, and whether a run longer than it is refused
  **[pending, experiment 3]**.
- **A handover that refreshes** **[pending, experiment 3]**.
- **Who starts the run.** A run started by the App through batten's jobs path, and one fired by the
  schedule **[pending, experiment 3]**.
- **The unchanged install file.** Installing the declared `requirements.txt` with the source folder
  as pip's working directory. The experiments used a copy with absolute paths.
- **The audit record.** It was not read back after the successful run.
- **`launch.py` and `--entry-module`.** The pinned file, its check in `load`, and the module start
  line; the experiments used `-c`.
- **Restricted egress.** A workspace whose serverless network policy restricts outbound access,
  with an allowance or a mirror.
- **aarch64.** Behaviour on an aarch64 machine. No run has landed there with retries ruled out.
- **Another operator.** The user role granted by someone other than the App's creator.
- **A real worker.** A real worker in a job, instead of the stand-in.

## 13. What the owner decides

1. Whether a declared job starts through a launcher that builds the locked venv for each run
   (decisions 1, 5 and 6).
2. Whether the launcher, a stdlib file pinned in the host document, may import the platform's
   `databricks.sdk` for the sign-in (decision 2).
3. Whether the job installs from the App's package source on every run, with that dependency
   (decision 3).
4. Whether handing the run's token to the job process in its environment is acceptable
   (decision 4), pending experiment 3.
5. Whether running as the App's principal is a documented operator step rather than a command
   (decision 7).
6. Whether batten's locks may list the ARM builds of the same packages (decision 8; open).
7. Whether ADR-024 decision 6's "starts from a deployment" includes the launcher (section 7).
8. Whether ADR-023 decision 4's "would install at start" stands against building the job's
   environment at each start (section 7).
9. Whether operator commands in a job use the same launcher (ADR-025's command list; open).

