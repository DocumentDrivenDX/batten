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
    - id: SD-043
      kind: informed_by
    - id: SD-045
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

**What goes to the owner** (section 13):
- question 1, whether a job builds its locked environment at every start. A yes accepts this
  record and its two readings of accepted sentences: ADR-024 decision 6, as amended by ADR-025, and
  ADR-023 decision 4;
- question 2, a lost firing;
- question 3, the user role on the App's principal;
- question 4, whether SD-037 rules 1 and 8 allow the launcher process and its token server beside
  the host child.

**One owner decision is written in, and it has landed.** On 2026-12-25 the owner answered that the
Linux aarch64 builds go into both locks ("Yes, both locks (recommended)"). That change is on main:
both locks list Linux aarch64 and Linux x86_64 (`LINUX_ARM` in `scripts/host_locks.py`; the digest
paragraphs of ADR-024 and ADR-025). Decision 8 follows from it.

Everything else in section 4 is design. Decisions taken by the coordinator of this work, from the
owner's stated rules, are marked **coordinator's decision**. They are not the owner's own answers,
and the owner can change any of them.

## 1. The question

An application declares jobs and schedules. The host binds them to Databricks Jobs, and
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

**The question:** what is the smallest design in which a declared job runs in exactly the locked
environment on serverless job compute? No lock is widened, and the start check is not weakened.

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
day. Decision 4 lists its results with their kinds.

**Setup.** Experiments 1 and 2 on the dev workspace, 2026-12-25, eight runs in all. Every run was on
x86_64 with Python 3.11.10, serverless environment version 2, `max_retries: 0` and
`disable_auto_optimization: true`. The launcher was a `spark_python_task` file with no
dependencies of its own.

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
  - With the Linux aarch64 builds in the locks (landed, decision 8), the machine no longer matters
    for the install. The two fields stay for one attempt (decision 8).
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
3. starts the job in that venv as a child process, with `python -P` and an environment built from
   an allow-list (decision 4).

The child is the whole host. `admit`, the principal check, the bindings and the run are unchanged,
and the start check is exactly as strict as in the App.

A serverless machine keeps nothing between runs, so the environment is built for each start. That
costs 35 to 72 s before the job starts (section 3) and depends on the package source (decision 3).
Whether to pay it is the owner's question 1 (section 13).

### Decision 2. The launcher is a stdlib file written by preparation, with the one environment builder (coordinator's decision)

**The file.** The launcher's source is a module of `novirhyza-batten-local`, `_job_launch.py`, in
the standard library. Preparation copies it, byte for byte, into the deployment
folder as `launch.py`. Preparation is the installed module `_preparation.py` (with `_install.py` and
`_installation.py`; SD-043 decision 10), which `scripts/prepare_databricks_app.py` only wraps, so the
copy and the `launcher: {path, sha256}` declaration below belong in that module. It is the same file for every deployment of one batten release.

**Its interface.**

```text
launch.py --install FILE --install-sha256 HEX --targets TARGET[,TARGET]
          --module MODULE -- ARGUMENTS...
```

- `--install` is the absolute path of the deployment's declared install file. pip runs in that
  file's folder, so its `./wheels/` lines resolve as in the App.
- `--targets` lists the lock's targets (decision 8).
- The child runs `python -P -m MODULE ARGUMENTS...` (decision 5).

**One environment builder.** The module's install function, which makes the venv without pip and
runs pip with `--require-hashes --only-binary :all:` in the install file's folder, is the one
builder of a locked environment from a declared install file. Its callers:
- the launcher, on the job's machine;
- `scripts/apps_profile.py`, which today installs the Apps profile in CI with its own pip call;
- the Apps runtime stand-in, whose process mode would build a fresh environment with
  `pip --require-hashes` (not built; section 11 lists what this record needs from the local
  stand-ins).

So the job's build and the local stand-in of the App's build are one code path. The Apps platform's
own build stays the platform's.

**Operator commands are outside this record.** The applications' own step launchers duplicate this
mechanism for operator commands. A later record settles them, after the owner's answers on ADR-025.

**Pin, for drift.** The host document declares the file as `launcher: {path, sha256}`, so the
environment digest pins it, and `load` in the child refuses a `launch.py` that differs.
- That detects a stale or replaced launcher **only when it still starts the honest child**.
- A changed launcher runs first, can ask the platform's sign-in for tokens, and decides whether and
  how the child starts. So the pin detects drift, not an attack (section 9).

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

**What verifies it, on this machine and in CI.** The launcher runs against a fabricated deployment
on one local stand-in of the workspace, not a stand-in of its own: a workspace stand-in whose jobs
routes run the printed task in a subprocess. That stand-in is not in the repository; section 11
says what it must do and what exists.
- **The machine.** Both locks list linux-x86_64 and linux-aarch64, so the case runs natively on
  Linux CI (Ubuntu x86_64, Python 3.11), and on a Mac inside a `linux/amd64` container, and a
  `linux/arm64` container runs the aarch64 target too.
- **The sign-in.** The fake signs in the launcher by M2M (`DATABRICKS_CLIENT_ID` and
  `DATABRICKS_CLIENT_SECRET`, with `REQUESTS_CA_BUNDLE` for its certificate). The launcher's own
  token server answers the child, as on serverless. The fake's tokens live 60 to 90 s, and the case
  runs about 4 minutes.

It shows:
- the child passes `admit`;
- the launcher refuses a changed install file and an unlisted target;
- a package added to the base interpreter does not reach the venv;
- **the child holds no credential**: its environment has no `DATABRICKS_CLIENT_SECRET` and no
  `DATABRICKS_TOKEN`, though the launcher signed in with a secret, and its SDK reports the sign-in
  type `metadata-service`;
- the child keeps signing in across several token lifetimes, and a failing token server ends the
  run visibly;
- the token server's refusals and its `expires_on` rule (decision 4).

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
- It holds the 61 locked wheels for each target, and the locks list two Linux targets.
- It must be refreshed with every lock change.

### Decision 4. The sign-in reaches the job process through the launcher (design)

The child holds no copy of a token. It signs in through an address the launcher serves, and every
token it uses is minted by the platform's sign-in in the launcher. Experiment 3 showed why: the
metadata-service sign-in worked on the dev workspace, and on this machine a copied token failed at
its expiry while the address kept signing in. A run may have no time ceiling.

**The handover.**
- In the platform's interpreter the launcher builds `WorkspaceClient()` (sign-in type `runtime` on
  serverless; M2M on the local stand-in).
- It serves the SDK's metadata-service answer (`access_token`, `token_type`, `expires_on`) on a small
  standard-library HTTP server for the child's lifetime. Each answer comes from
  `config.authenticate()` of that client, so the launcher's own sign-in mints every token.
- The child gets the three handover names and no token: `DATABRICKS_HOST`,
  `DATABRICKS_METADATA_SERVICE_URL` and `DATABRICKS_AUTH_TYPE=metadata-service`.
  - They are not printed, not in a file, not on the command line and not in the job's parameters.
  - The sign-in type is set because the job's settings also put `DATABRICKS_CLIENT_ID` into the
    environment. The SDK refuses two methods ("metadata-service and oauth", observed).
- The SDK in the child asks the address again before a token runs out. It renews 40 s before
  expiry (`oauth/__init__.py` of the locked SDK, cited in the experiment 3 record).

**`expires_on`, one rule.** `config.authenticate()` returns headers only, so the launcher does not
know the token's real expiry from it. The rule:

> `expires_on` is the time of issue plus 60 s. Where the launcher's sign-in exposes the underlying
> token's expiry, `expires_on` is the earlier of the two.

Why this rule:
- **The short fixed bound** limits how long the child holds a token the launcher can no longer vouch
  for. With renewal 40 s before expiry, the child asks about every 20 s, which costs nothing.
- **The cap** means the child never holds a token past its issuer's stated expiry, where the issuer
  states one. That is a requirement of the local workspace stand-in (section 11), and on its M2M
  sign-in it holds exactly.
- **Where the sign-in exposes no expiry**, as with the platform's `runtime` sign-in, the bound
  alone applies. A token that expires underneath the child can be used for at most about 20 s, until
  the child's next renewal returns a fresh one from the platform's client. A call in that window
  fails with an authentication error; it is never made as another identity. Whether that window
  ever occurs on serverless is not observed.

How it is tested on this machine, against the fake:
- the fake's token lifetime is shorter than 60 s, and the fake records each token's use against its
  expiry: no call uses an expired token;
- a launcher sign-in that exposes no expiry: the child renews about every 20 s, and the fake's
  record shows the window bounded;
- the fake stops issuing from a moment on: the server answers an error, and the run ends `FAILED`
  with the reason.

**The child's environment is an allow-list.** The launcher builds it from nothing:
- it keeps `PATH`, `LANG`, `LC_ALL`, `TZ`, `TMPDIR`, the proxy names (`HTTP_PROXY`, `HTTPS_PROXY`,
  `NO_PROXY`, and their lower-case forms) and the certificate names (`SSL_CERT_FILE`,
  `REQUESTS_CA_BUNDLE`);
- `HOME` is the child's fresh temporary directory, so no configuration file under the launcher's
  home reaches it;
- every other name is dropped. That includes every `DATABRICKS_*` name, every credential or
  configuration-file variable, and `PYTHONPATH`, `PYTHONHOME` and `PYTHONSTARTUP`;
- then it adds the three handover names.

The child's own `apply` then sets the `--setting` values, as today. CI asserts that the child holds
no `DATABRICKS_CLIENT_SECRET` and no `DATABRICKS_TOKEN` while the stand-in launcher is signed in by
M2M (decision 2).

**The token server.**
- **Its address.** It binds `socket.gethostbyname(socket.gethostname())`. On serverless that is the
  container's address; loopback is refused there, even from the launcher to its own server
  (observed). On a laptop or CI the same call may give a loopback or a local address, and the server
  binds it.
- **Its peers.** It answers only a connection from the bound address, or from a loopback address
  when the bound address is loopback. Any other peer gets a refusal and no token.
- **Its host header.** It answers only a request whose `X-Databricks-Host` is the handed-over
  `DATABRICKS_HOST`.
- **Its path.** The path holds an unguessable value made for each run. Any other path gets a
  refusal.
- **Its life.** It closes when the child exits, before the launcher ends.
- **Its failures.** If `authenticate()` fails or takes longer than a short bound, it answers an
  error, not a token.

Each rule has a local test: a refused peer address, a wrong host header, a wrong path, a refused
connection after the child exits, and an error answer.

**Why this is acceptable.**
- **What a token from the address can do.** Everything the job's `run_as` principal can do through
  the workspace API. That is the credential the platform's runtime sign-in gives any code in today's
  wheel task.
- **Who can ask the address.**
  - A process on the same machine that knows the URL: the child, and any process of the same
    operating-system user through `/proc/<pid>/environ`.
  - Whether processes on other machines can reach the container's address is not observed. The peer
    check and the unguessable path are there for that case.
  - The documentation says nothing about other tenants of a serverless machine.
- **Whether application code can ask it.** Yes, and that is no new reach.
  - In today's wheel task, the same code can call `config.authenticate()` itself.
  - In the App, the platform puts the App's own `DATABRICKS_CLIENT_ID` and
    `DATABRICKS_CLIENT_SECRET` into the host process's environment, where hooks and application code
    run. The headless-browser guide notes that the secret "stays in the host".
- **Why the environment, not a pipe.**
  - The public `bindings()` takes nothing, and the application's own `WorkspaceClient()` and batten's
    principal check both read the environment.
  - Handing a client over would change that signature, and it gains nothing.
- **How long a token lives** (resting on the showing on this machine; the table below). Each answer
  carries its own expiry, and the child renews before it. So a run's sign-in lasts as long as the
  platform interpreter's own sign-in can mint tokens. That matters inside a run:
  - a model alias's application credential calls `WorkspaceClient().config.authenticate` on every
    model call (`_model_serving.py:32`);
  - a new database connection asks the SDK for a fresh database credential;
  - one application's runs have no time ceiling and a worst case of about 40 minutes.

**Which sentences rest on which kind of evidence.**

| Sentence | Evidence |
|---|---|
| The metadata-service sign-in works in the venv, names the principal, and the entry point succeeds with it | Observed on the dev workspace (experiment 3) |
| Loopback is refused on serverless, and the container's own address works for children | Observed on the dev workspace |
| `DATABRICKS_CLIENT_ID` collides with the metadata-service sign-in, and the explicit type fixes it | Observed on the dev workspace |
| The child renews before a token runs out, and keeps signing in past any one token's lifetime | Shown on this machine: 240 s run, tokens of 100 s, the child started by a second process, four token requests, no failure of the person read, with the locked SDK's own client code. The PostgreSQL connection in that run used plain psycopg with no workspace token, so it shows nothing of the sign-in |
| A copied token ends the run's sign-in at its expiry | Shown on this machine: Unauthenticated at 120 s |
| How long a token lives within a run, as the paragraph above says | Rests on the showing on this machine |
| The `expires_on` rule, the allow-list, the peer and host-header checks, the bind address off serverless | Design, to be tested on the fake (decision 2). Not run anywhere |
| The timeout of the SDK's own request to the address | **Not observed** |
| How long the platform interpreter's own sign-in can mint tokens, and whether it renews inside an 80-minute run | **Not observed.** The workspace runs read ended within about 70 s: seven requests, none after a token expired. The 80-minute run's output was never read |
| Whether other machines can reach the container's address | **Not observed** |

**If the unobserved part turns out otherwise**, the run fails. It never runs without an identity.
- **Before the child starts.** The launcher mints one token first. If the platform's sign-in fails,
  the launcher stops with the reason, and nothing of the application has run.
- **During the run.** If the platform's sign-in stops minting, the server answers with an error, not
  a token, and never waits longer than its short bound on `authenticate()`. The child's call then
  fails with an error.
- **No other identity.** The child holds no other credential: no token, no client secret, and its
  sign-in type is pinned. So a failed request is a failed call, never a call as someone else.
  - batten's refusals and the function's failure end the entry point with a failed outcome;
  - the launcher raises with the child's exit code (decision 9);
  - the run is `FAILED`, with the reason in the run output's error field. The state message stays
    the platform's generic one (observed).
- **The quiet case.** An application that catches a model error and returns a normal result turns
  a failed sign-in after a renewal into a normal-looking result. Batten cannot see it (section 12).
- **What it means for the run.** A failure after effects began is an interrupted run under ADR-018
  decision 5, as for any other failure.
  - If the platform's own sign-in proves shorter than a run, an application keeps `timeout_ms`
    below the sign-in's life.
  - **Declare `timeout_ms` now in any case**, as the bound on a hung run. Batten writes no
    `timeout_seconds` unless `timeout_ms` is declared, and with one slot per job (decision 6) a
    hung run holds it until someone cancels the run.

**Who starts the run.**
- **By the App** (observed on the dev workspace). The App's call through batten's `start` returned a
  run id, state running and `started_by`.
  - The run ended `TERMINATED`/`SUCCESS`, trigger `ONE_TIME`, creator a service principal.
  - It ran as the principal, the entry point succeeded, and two audit rows (started, succeeded)
    were read back with a service-principal actor.
  - It needed `CAN_MANAGE_RUN` on the job. Without it the start answered `unknown_job`.
- **By another job** (observed on the dev workspace). From a child with the handed-over sign-in,
  `run-now` on a second job was refused (`PermissionDenied`: needs Manage Run, Owner or Admin) until
  the job's owner granted `CAN_MANAGE_RUN` on the second job. Then it was accepted. The second run is
  `ONE_TIME`, and its creator is a service principal.
- **By the schedule.** The firing was observed: a run with trigger `PERIODIC`, run as the App's
  principal, `RUNNING` when read. Its entry point result, final state and audit row are **not
  observed**, because the sign-in expired before that run's output could be read. On this machine,
  a second process started the launcher the way the schedule would, against a local PostgreSQL, and
  it ran to the end. That says nothing of run-as, the `PERIODIC` trigger or the rights on a job.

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
     The two names are compared **normalised**, as packaging normalises distribution names: lower
     case, with every run of `-`, `_` and `.` read as one `-`. So `My_App` and `my-app` match.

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

**Environment.** The allow-list of decision 4.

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
- **`max_concurrent_runs: 1` and `queue: {enabled: true}`** on the job;
- `run_as` as today.

Environment version 2 is the only supported one with Python 3.11, and its support ends on
2027-11-21.

**Queueing.** Batten's own backend sets `max_concurrent_runs` to 1 and no queue
(`databricks.py:189`). With one slot and no queue, a run started while another runs is skipped, not
held. `job-definitions` therefore writes the queue setting, so a firing or a start that overlaps a
running run waits for the slot. Batten already reads a queued run as queued. This is design; a
queued run of a printed definition is not observed.

**The arguments.**
- **`--bundle-path` and `--deployment-path`** stay the absolute workspace paths of the bundle and the
  deployment folder, passed to the child unchanged. The source folder is the folder of the declared
  install file, which by default is the deployment folder's parent (`--app-source`).
- **`--task-template`** stays as an allow-list. It may set only `timeout_seconds`,
  `email_notifications`, `webhook_notifications`, `notification_settings` and `health`, and any other
  key is refused with its name. An existing template that lists the wheels in `libraries`, adds
  `environments`, or names another task type, is therefore refused when `job-definitions` reads it,
  with the reason, not silently ignored. The guide gives the replacement (section 10).

**`job-definitions` is the only writer** (coordinator's decision, in SD-043's form). The host never
writes a job definition.
- SD-043's slice 4 gives the host's jobs client a task factory that refuses definitions, and removes
  `jobs_api` and `jobs_task`. Setting them is then a type error, not a runtime refusal (SD-043
  decision 2).
- This record adds no refusal of its own. Its slices 1 and 2 come after SD-043's slice 4
  (section 11), so `jobs_task` is already gone when they land, and with it the job command's check
  that requires it (`_job_command.py:143-144`).
- **Code that builds `DatabricksJobs` itself** and calls `declare` with its own task is outside the
  host. It replaces the launcher, as editing the job definition does (section 9). On the Databricks
  host, definitions come only from `job-definitions`, and no new public factory is added.

### Decision 7. The right to run as the App's principal is a documented operator step (coordinator's decision)

No operator command is added. Whether the owner accepts the reach of this step is the third
question of section 13.

**The user role.**
- The operator reads the App principal's role rules first, in the workspace settings (Identity and
  access, Service principals, Permissions) or from the access-control rule-set endpoint.
- If they hold `servicePrincipal.manager`, they grant themself `servicePrincipal.user`, sending the
  existing rules back.
  - That was observed for the App's creator on the dev workspace on 2026-12-25.
  - The documentation does not say who holds roles on an App's principal.
- Otherwise a manager grants it: an account admin, or whoever holds the manager role.
- Do not grant it to the workspace `users` group.
- Whoever holds the user role can create a job that runs any code as the principal.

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
already says. That includes a job that a job starts.
- Without it, a start from the App answered `unknown_job`, and a start from another job's child was
  refused with `PermissionDenied` (observed).
- The job's owner or a workspace admin grants it.

**Not tied to the App's principal.** Batten's design does not require the job to run as the App's
principal. `runAs` is the one `service-principal:` identity in the host document
(`_jobs_plan` in `_deployment.py`). Another principal would need its own database role, read access to the
scope, and the folder grant. Nothing in batten provisions those.

### Decision 8. The CPU architecture, and every stop before the host (design, with the owner's lock decision)

**The locks list Linux aarch64.** The owner decided on 2026-12-25 that the Linux aarch64 builds go
into both locks ("Yes, both locks (recommended)"), and the change has landed: ADR-024 and ADR-025
carry the new digests and a paragraph recording the acceptance, `scripts/host_locks.py` resolves
`linux-aarch64-py3.11`, and the jobs guide says both locks list both Linux targets. The launcher
installs whichever of the two Linux targets the machine is, and no observed serverless machine
stops on its architecture. ADR-024 decision 1 still reads "defined only for CPython 3.11 on Linux
x86_64"; the lock change did not amend it. This record edits no ADR (section 10), so amending
decision 1 and ADR-025's matching sentences is a separate change to those records, which this
record does not make and does not schedule.

**The check stays.** Before it creates anything, the launcher compares the machine (`sys.platform`,
`platform.machine()`, Python major and minor) with `--targets`.
- **The lock lists the machine's target.** The launcher installs it. The install file carries every
  locked hash for every target, so pip picks the matching wheels.
- **It does not** (a machine that is neither listed Linux target, such as another operating system,
  architecture or Python minor version). The
  launcher stops before it creates the venv or starts any of the application, with a plain reason:
  "this machine is linux-riscv64-py3.11; the lock lists only linux-x86_64-py3.11 and
  linux-aarch64-py3.11; nothing of the application ran". The task fails, and the reason is in the run's output.

**What a stop before the host means.** The same follows from every stop before the host starts:
- no listed target (now a machine of neither Linux target, which no observed serverless machine is);
- an unreachable package source;
- a failed venv;
- a platform sign-in that cannot mint the first token (decision 4);
- a platform abort before the child runs.

Under ADR-018 decision 5 a run is at most once, and only `max_retries: 0` together with
`disable_auto_optimization: true` gave one attempt (section 3). So:
- The run is not repeated. Nothing of the application ran: no ledger entry, no audit record, no
  effect.
- **A scheduled firing so stopped is lost**, and the next comes at its time. It is visible only as a
  failed run whose output names the reason. Whether the owner accepts that is question 2 of
  section 13.
- A repeat would be safe in this case, because nothing ran. But the platform cannot be told to repeat
  only a stop before the host; its retries also repeat a run that failed after effects.

**`catch_up` (CONTRACT-020)** does not recover it, on either host.
- `catch_up: latest` fires once the most recent firing missed during downtime. The local supervisor
  implements it (`batten/jobs/_supervisor.py:46-52`). The Databricks backend does not use it
  (`batten/jobs/databricks.py` has no reference to it), so on Databricks it has no effect today.
- A stop in the launcher is not a missed firing in either sense. The firing happened and its run
  failed, and at-most-once governs it.

### Decision 9. The launcher ends without `sys.exit` (design)

- When the child exits 0, the launcher returns normally.
- When the child exits non-zero, or the launcher stops itself, it raises an exception that names the
  reason and the child's exit code. The job runtime reports even `SystemExit(0)` as a failure.
- The child's output passes through unchanged.

## 5. What each process does after the change

**The launcher**, in the platform's interpreter, in this order:
1. Compare the machine with `--targets` (decision 8).
2. Hash `--install` and compare it with `--install-sha256`.
3. Build the environment with the one builder (decision 2): `python3.11 -m venv --without-pip
   <tmp>/batten-venv`, then `python -m pip --python <venv>/bin/python install --require-hashes
   --only-binary :all: -r <install file>`, in the install file's folder.
4. Mint one token, and start the token server on the bind address (decision 4).
5. Build the child's environment from the allow-list, start the child (decision 5), wait for it,
   close the token server, and end (decision 9).

**The child** runs today's job command unchanged: `apply`, `admit`, the run request,
`check_entry`, the principal check, `bindings()`, then `execute_job`. The only addition is that
`load` compares `launch.py` with its declaration.
- The function arrives as the job parameter `--function`, and the launcher passes it through
  unparsed.
- Under SD-045 (accepted) a job's function is any declared operation id without whitespace,
  underscores included. The launcher puts no pattern of its own on it.

**The application's code** does not change.

## 6. Before and after SD-043's slices

SD-043 is accepted. It moves the model, the secrets source and the jobs client into the approved
documents, in slices: secrets is slice 3, and the jobs client is slice 4. This record's slices 1 and
2 come after slice 4 (section 11). The left column is today's code; the right column is after the
slice named.

| Where they meet | Before | After SD-043's slices |
|---|---|---|
| Settings the job receives | `--setting` parameters, passed through by the launcher unchanged | The same, without the authors |
| `DATABRICKS_CLIENT_ID` | Set by the settings, so the launcher sets `DATABRICKS_AUTH_TYPE=metadata-service` | SD-043 does not remove the name from the settings, so the same setting is needed |
| How secrets are read | The application's `bindings()` reads the ledger key from the scope with the SDK. In the venv it signs in through the launcher's address, as experiment 3 observed | Slice 3: batten reads its own keys through the bound source, with the same client and sign-in. SD-043 refuses environment names only for batten's own keys, not for the workspace sign-in |
| The jobs client and `jobs_task` | The host builds the client from `jobs_api` and `jobs_task`; nothing calls its `declare` | Slice 4: batten builds the jobs client itself, and its task factory refuses definitions. `jobs_api` and `jobs_task` are gone, and setting them is a type error. This record's slices land after it |
| The bootstrap workspace credential | The compute's own sign-in, which the launcher serves to the child through its address | Unchanged. SD-043 decision 5 says "In a job it is the compute's ambient identity". The child holds no copy: every token it uses is minted by the compute's own sign-in, in the launcher. Section 7 lists the sentence |
| The workspace host | The child's `DATABRICKS_HOST` is the value the launcher took from the platform | SD-043 decision 12 compares the job's client host with the document. That host is the value the launcher handed over, so the comparison is as strong as on today's job |

## 7. Accepted records, sentence by sentence

The claim: the launcher runs in the platform's interpreter before the host starts, so no sentence
of ADR-024 or ADR-025 is **edited** by this record. Some sentences are **read anew**. This section
lists each sentence that comes near the launcher, with the reading this record takes.

**ADR-024**
- **Decision 1:** "defined only for CPython 3.11 on Linux x86_64 with glibc 2.34 or later … The host
  refuses any other interpreter minor version." Unchanged by this record. The child is 3.11.10 on
  glibc 2.35. The Linux aarch64 lock change has landed but did not amend this sentence, which
  still says x86_64 only. Amending it is a separate change to ADR-024, not this record's.
- **Decision 3:** "pip records that hash … (decision 4; checked with pip 24.0)". Unchanged. The job
  uses the job environment's pip 24.2, and the check passed with declared archive hashes.
- **Decision 4:** "The App installs exactly the declared install file." It speaks of the App. The
  launcher installs the same declared file, unchanged, from its folder. The experiments used a copy
  with absolute paths, so the unchanged-file install is unproven (section 12).
- **Decision 4:** "This holds only if the platform built the App from the declared file … The
  control is the deployment." Unchanged. In a job the launcher builds, and the control is the
  deployment together with the job definition.
- **Decision 5, "What is guaranteed":** unchanged, with the launcher in the platform's place.
- **Decision 6, as amended by ADR-025, read anew.** ADR-024 says: "Everything that starts from a
  deployment calls `admit`: the App, an embedding application, jobs and operator commands." ADR-025
  amends it: "the operator commands check their own profile, not the App's". As amended, the App,
  an embedding application and jobs check the `databricks-apps` lock.
  - The launcher reads the install file from the deployed source, runs pip, and starts the job
    without calling `admit` itself.
  - This record reads it as the job's counterpart of the Apps build, which also installs
    `requirements.txt` without calling `admit`. The host it starts calls `admit` first, against the
    `databricks-apps` lock.
  - The launcher imports no batten module and loads no deployment document.
  - **Accepting this record is accepting that reading.**
- **Decision 7:** "CI installs the Apps profile on Python 3.11 …". Unchanged. `scripts/apps_profile.py`
  calls the one builder of decision 2, and a launcher case is added beside it.
- **Consequences:** "ships the `requirements.txt` the preparation writes unchanged, and runs
  `python -P -m <module>`." Unchanged. The child's start line is exactly that.

**ADR-025**
- **Problem**, "serverless environment version 2 (Python 3.11.10, x86_64) is the only compute there
  that matches", and **decision 1**, "That covers serverless environment version 2 and the
  operator's Mac". The documentation says version 2 machines may be aarch64, so these sentences hold
  only on x86_64 machines as written. The locks now list Linux aarch64 (landed, decision 8), but the
  lock change did not amend these sentences, and this record does not.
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
- Rules 3 and 4 hold: the launcher starts no interpreter of another language, and the set installed
  is the lock, unchanged.
- **Rule 1** ("A Batten host is one Python process … the Databricks hosts and their jobs") and
  **rule 8** ("A host runs no secondary runtime or application server process beside itself", added
  by #359) are the open point. The host is the child: it is the one process that runs batten's code
  and the application's. But the launcher is a second Python process, alive for the whole run, and
  it runs an HTTP server (decision 4) beside the host. So this record does not claim that rules 1
  and 8 are untouched. It reads them as allowing it, and asks (question 4, section 13), because
  - the launcher is batten's own pinned standard-library file, the same for every deployment of a
    release;
  - it loads no application code and no batten module;
  - its one server binds the container's address, answers only its own child's sign-in, and serves
    no application request.

  That is a reading of an accepted rule, like the two of question 1. The launcher process is
  neither a secondary runtime nor an application server, but rule 8's text does not say so, and a
  launcher is not named in it.
- Section 5, item 1 ("file hashes are checked when the install file is installed") fits: for jobs,
  the launcher is that installation.

**SD-038.** It also uses the word "launcher", for a container platform's start-up. The two are
unrelated: this launcher belongs to the job path alone (`job_main` selects its platform through
`platform_named(deployment.platform)`), and does not touch SD-038's.

**SD-043 (accepted), decision 5:** "In a job it is the compute's ambient identity." Unchanged. The
child's sign-in is the compute's own: the launcher serves tokens that the platform's runtime
sign-in mints, and the child keeps no copy.

**SD-043, decision 2:** "Setting them is then a type error, not a runtime refusal." Unchanged. This
record adds no runtime refusal of `jobs_task` (decision 6).

**SD-045 (accepted).** A job's function is any declared operation id. The launcher passes it
through unparsed (section 5).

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
- **A copy of the run's token in the child's environment.** It worked in experiment 2. A copy ends
  the run's sign-in at its own expiry: shown on this machine, Unauthenticated at 120 s. A run may
  outlive it (decision 4).
- **The launcher's environment minus a list of names.** A name the list misses reaches the child.
  The allow-list of decision 4 drops what it does not name.
- **The principal's own OAuth secret in the child.** It needs a secret created for the App's
  principal and stored somewhere, where today none exists.
- **An `expires_on` copied from nowhere.** `config.authenticate()` gives no expiry, so any longer
  fixed value would let the child hold a token past its issuer's expiry. Decision 4's rule bounds it.
- **`--entry-module`.** Rejected by decision 5.

## 9. Who can change what

| Who | Can change | Effect |
|---|---|---|
| Whoever can edit the job definition (`CAN_MANAGE`) | The task's file and parameters | Runs any code as the principal, as today. The launcher adds nothing |
| Whoever holds `servicePrincipal.user` on the principal | Can create a job with `run_as` set to it | Runs any code as the principal (decision 7; section 13, question 3) |
| The App's principal (`CAN_MANAGE_RUN`) | The job's parameters on a run: function, inputs, run key | As today. It cannot edit the task |
| Whoever can write the deployed source folder | `launch.py`, the install file, the wheels | A changed `launch.py` runs first, with the platform's sign-in. `load` makes it visible only if it still starts the honest child. A changed install file or wheel is refused by its declared hash and the lock check. Nothing new: today such a writer can replace a wheel that the wheel task installs without a hash |
| Code that builds `DatabricksJobs` itself | The job's settings, through `declare` | Resets the job to what it writes, as editing the job definition does |
| A process that knows the token server's address and can reach it | A token of the run's principal, if it connects from the bound address with the right host header and path | The same reach as code in today's wheel task (decision 4) |
| The workspace's serverless network policy | Whether the package source is reachable | A start stops before any of the application runs |

## 10. Records that change

Each change is made in the pull request of the slice that builds it, with these sentences or close
to them.

**No sentence of ADR-024, ADR-025 or ADR-023 is edited by this record.** Section 7 lists:
- **the two sentences this record reads anew:** ADR-024 decision 6, as amended by ADR-025, and
  ADR-023 decision 4;
- **ADR-024 decision 1 and ADR-025's "covers serverless environment version 2"**, which the lock
  change for Linux aarch64 did not amend. This record does not amend them either; their
  amendment is a separate change to those records (decision 8).

**SD-043 (accepted).** No sentence changes (section 7).

**ADR-018 (proposed).** Replace the consequence that begins "The Databricks entry point exists"
with:

> The Databricks entry point exists (`batten-databricks job`) and extends admission: the
> application declares `jobs`/`schedules`, the host binds them with one service principal. It asks
> the workspace who it is signed in as and refuses, before it opens the database or records
> anything, unless that is the bound service principal. A person who runs the command or owns the
> job is refused, so the record never names a principal that did not act. The printed job
> definitions set `run_as` to that principal. On serverless compute a job starts through batten's
> launcher (SD-044). The launcher builds a venv from the declared install file at each start and
> starts the job in it with `python -P`, so the job passes the same start check as the App.

Add a consequence:

> A firing that stops before the host starts is lost and not repeated, because `max_retries: 0`
> with `disable_auto_optimization: true` keeps every run to one attempt and nothing of the
> application ran. Such stops are a machine neither locked Linux target covers, an unreachable package source,
> or a platform abort. `catch_up` does not recover it.

**Jobs guide (`docs/helix/guide/developer/jobs.md`).**

- **The Databricks backend.** After the example that ends `await backend.declare()`, add:

  > On the Databricks host, job definitions come only from `batten-databricks job-definitions`.
  > The host never writes one. Code that calls `declare` with a task of its own replaces the
  > launcher, and the job then no longer starts in the locked environment.

- **"What a run executes".** Replace "prints the job definitions (python wheel task `batten-databricks`)" with:

  > prints the job definitions: a Python script task that runs the deployment's `launch.py` on
  > serverless environment version 2, with `max_retries: 0`, `disable_auto_optimization: true`,
  > one concurrent run and queueing on

- **"Jobs of a release with hooks", the item that begins "Print the definitions with".** On main
  that item now also discusses the two Linux targets and the retry choices. Keep those two
  discussions (the architecture paragraph, which no longer needs a machine-type caveat in the
  launcher's text, and the retry paragraph from "Choose retries for the job itself" to the
  read-back sentence). Replace the sentence "List your wheel in the task template's libraries or
  environment." and the last sentence, "`job-definitions` does not print the job's `environments`;
  add the environment with the `dependencies` of your install to the printed JSON before you
  create the job.", with:

  > The launcher installs your wheel from the deployed source with the rest of the declared install
  > file, and starts your console script in that environment after checking that it belongs to the
  > declared application wheel. `job-definitions` prints the retry settings and the environment
  > itself. The task template may set only `timeout_seconds`, `email_notifications`,
  > `webhook_notifications`, `notification_settings` and `health`.
  >
  > An existing template with `libraries`, `environments` or a task type is refused when
  > `job-definitions` reads it, with the key's name. Replace it: remove `libraries` and
  > `environments` (the declared install file already lists your wheel), remove the task type and
  > the retry fields (the printed task sets them), and keep only the allowed keys. For example
  > `{"email_notifications": {"on_failure": ["<operators' list>"]}}`.

  The `jobs_task` item and `jobs_task=...` in the example go with SD-043's slice 4, which lands
  first (section 11).

- **"What the job's compute needs".** After the paragraph that begins "Serverless compute sets no
  environment variables", add:

  > A job starts through batten's launcher. It builds a virtual environment from the declared
  > install file at every start (35 to 72 seconds measured) and starts the job in it, as the App
  > starts. It installs from the same package source as the App, so the job's compute must reach
  > that index or mirror. A workspace with restricted outbound access needs the same allowance for
  > serverless job compute. The launcher serves the run's own sign-in to the job process through an
  > address on the machine. The job process holds no token and no client secret, and nothing of the
  > sign-in is in parameters. On a machine that neither Linux target of the lock covers, it stops
  > before anything of your application runs and says why. The job keeps the machine's `PATH`.
  > Batten promises no executable there.

- **"Who a job runs as".** After the paragraph that begins "The printed definitions set `run_as` to
  the bound service principal", add:

  > Read the App principal's role rules first: workspace settings, Identity and access, Service
  > principals, Permissions. If you hold the manager role on it (on the dev workspace on
  > 2026-12-25 the App's creator did), grant yourself the user role, keeping the existing rules.
  > Otherwise ask whoever holds the manager role, or an account admin. Whoever holds the user role
  > can create a job that runs any code as the principal: grant it only to the App's operators,
  > never to the workspace `users` group. Deploy the source to a folder of its own, outside any
  > person's home, and give the principal `CAN_READ` on it. The job reads the launcher and the
  > wheels from there as the principal.

- **"How long a run may take".** Add:

  > Declare `timeout_ms` on every job. Batten writes no `timeout_seconds` without it, and a job has
  > one run at a time, so a hung run holds the job until someone cancels it. Keep it below the
  > life of the compute's sign-in if that proves shorter than a run.

- **Limits.** Replace the two items that begin "The Databricks entry point ran with a stand-in
  worker, before the start check of the whole environment" and "The start check refuses
  serverless" with what the local evidence of slice 3 shows, in words close to:

  > **A job starts through batten's launcher, shown on the local stand-in.** On the stand-in of the
  > workspace, a declared job and a declared schedule start through the launcher and pass the start
  > check of the whole environment, as the application's service principal. It has not run on a
  > Databricks workspace since the launcher was built. On 2026-12-25, before the launcher, a job
  > started from the platform's own interpreter was refused at the start check.

  Add:

  > Serverless compute does not promise a CPU architecture. Both locks list Linux x86_64 and Linux
  > aarch64, so either machine installs and passes the start check. A run on a machine neither
  > target covers stops before the job starts.

  Add:

  > Each run pays 35 to 72 seconds before the job starts, plus the platform's own start, which was
  > not measured. With one concurrent run and queueing on, runs started together wait for each
  > other, so a firing that starts several runs stretches by that much per run.

**`docs/SERVICES.md`, jobs row.** Unchanged until the workspace confirmation of section 11 exists.

**ROADMAP.** "A declared job in the locked environment on serverless", listed as not built, until it
runs.

## 11. Slices, order and size

**What this record needs from the local stand-ins, and what exists.** There is no written plan
for the workspace stand-in in the repository, so the dependencies are stated here in words. On
main there is:
- the one local database stand-in, `tests/lakebase/lakebase_fake.py`, merged in #350 and described
  in `AGENTS.md`;
- the catalogue of recorded workspace answers in `tests/stand_in/` (#348), which holds the shapes
  of the jobs routes (`create`, `get`, `list`, `run-now`, `runs/get`, `runs/get-output` in
  `shapes_jobs.py`) and tests that the locked SDK parses them;
- `FakeWorkspace` in `tests/platform_assets/fake_workspace.py`, which has job runs and fault
  injection for the bundle provider but **no jobs routes**;
- SD-043's `batten.testing.FakeWorkspace`, which is a design only: its jobs part (slice 4) records
  calls and refuses definitions.

Not on main, and not owned by this record, so every slice below waits for it:
1. **A workspace stand-in that answers the jobs routes** from the recorded shapes, and signs in
   the launcher by M2M with tokens that live 60 to 90 s, records each token's use against its
   expiry, and can stop issuing on demand (decision 4).
2. **Job execution on that stand-in.** First it runs today's stock job entry in a subprocess; after
   this record's slices 1 and 2 it runs the printed launcher task instead.
3. **An Apps runtime stand-in with a process mode** that builds a fresh environment with
   `pip --require-hashes`, and calls the one builder of decision 2.
4. **`scripts/installation_run.py --workspace local`**, which does not exist, and the move of
   `scripts/workspace_host.py embedded-job` onto it.

If that work is renamed, split or not done, these slices wait. This record asks for no change to
it beyond the four items.

**The order** is one chain, with no cycle:
1. SD-043's slices up to its slice 4, which removes `jobs_api` and `jobs_task`.
2. Item 1 above, built with SD-043's slice 4.
3. Item 2 above, running today's stock job entry.
4. This record's slices 1 and 2, together. The stand-in then runs the printed launcher task instead
   of the stock entry.
5. This record's slice 3, on item 4 above, with item 3 moved onto the one builder.

Slice 3 is the last slice. Every slice merges on local evidence, and none needs a workspace
sign-in.

**The slices.**
1. **The launcher, its pin and the one builder.** About 150 lines of code and 200 of tests.
   - `_job_launch.py` with the interface of decision 2 and its install function;
   - `scripts/apps_profile.py` and the Apps runtime stand-in (item 3 above) call that function;
   - preparation (`_preparation.py`, with `_install.py`) writes `launch.py` and declares `launcher`;
   - `load` compares it;
   - the token server, its refusals, its bind address and its `expires_on` rule, and the allow-list
     environment;
   - the CI case on the job execution of item 2 above (decision 2): Linux natively, a Mac in a `linux/amd64` container, the
     launcher signed in by M2M, the assertion that the child holds no credential.
2. **The printed definition and the entry module.** About 110 lines of code and 150 of tests.
   - `job-definitions` prints the script task, the version 2 environment, the retry settings, the
     queue setting and the launcher parameters;
   - the task template becomes an allow-list;
   - `batten.hosting.databricks.entry_point`, with its refusal of a distribution other than the
     declared application's, by normalised name;
   - tests in `test_databricks_embedded_jobs.py` and `test_databricks_jobs_deployment.py`.
3. **The installation run, locally.** About 100 lines.
   - `scripts/installation_run.py --workspace local` creates the printed definitions unchanged on
     the stand-in, grants `CAN_READ` on the folder, and starts them by hand, from the App stand-in,
     by the schedule and from another job;
   - the user-role step is documented;
   - ADR-018's text and the guide are applied here, including the Limits text, which says what the
     stand-in shows and that the launcher has not run on a workspace (section 10).

**A later confirmation, not a slice.** When a workspace sign-in exists, an independent run from a
pushed head covers the stock and embedded paths, started by hand, by the App, by the schedule and by
another job. It gates nothing in this record. If it passes, the `SERVICES.md` jobs row and the
ROADMAP entry change, and the Limits item drops "not run on a workspace". Section 12 lists what only
that run shows.

## 12. What remains unproven

- **The platform's own sign-in over a long run.** How long the platform interpreter's sign-in
  can mint tokens, and whether it renews inside an 80-minute run. The workspace runs that were read
  ended within about 70 s. Renewal is shown on this machine only (decision 4).
- **A model call and a Lakebase connection after a renewal, on the workspace.** On this machine
  only the person read held across renewals; the PostgreSQL connection in that run used plain
  psycopg with no workspace token. The Lakebase sign-in, the model call and the secret read were not
  repeated past a token's expiry.
- **The quiet case.** A model call that fails after a renewal surfaces as a model error. An
  application that catches the model error and returns a normal result makes the failed sign-in
  look like a normal result. Batten cannot tell the two apart; the run ends `SUCCESS`.
- **The `expires_on` window on serverless.** Whether the platform's `runtime` sign-in exposes an
  expiry, and whether the bounded window of decision 4 ever occurs.
- **The timeout of the SDK's request to the address.** Not observed.
- **Whether other machines can reach the container's address** where the token server listens.
- **The allow-list environment on serverless.** The experiments removed three names from the
  inherited environment. Whether the platform needs a name the allow-list drops is not observed.
- **The queue setting.** A queued run of a printed definition is not observed.
- **The scheduled run's result.** The firing is observed. Its entry point result, final state and
  audit row are not.
- **The unchanged install file.** Installing the declared `requirements.txt` from its own folder. The
  experiments used a copy with absolute paths.
- **The launcher pieces.** `launch.py`, its check in `load`, `batten.hosting.databricks.entry_point`
  with its application check, and the token server's refusals. The experiments used `-c`.
- **Restricted egress.** A workspace whose serverless network policy restricts outbound access, with
  an allowance or a mirror.
- **aarch64.** A run of the aarch64 target on an aarch64 machine. The locks list it, and the jobs
  guide records it installed in a `linux/arm64` container on 2026-12-25; no workspace job has
  installed the lock on an aarch64 attempt.
- **Another operator.** The user role on an App's principal for someone who did not create the App.
- **psycopg's OpenSSL abort.** SD-035 records that serverless jobs aborted intermittently on an
  OpenSSL self-test inside psycopg's binary build, about half of them, at random. Neither experiment
  hit it. Whether the venv changes it is unknown. Under at-most-once such an abort fails the run:
  - before the host starts, it is a lost firing (decision 8);
  - after effects began, it is an interrupted run (ADR-018 decision 5).
- **A real worker.** A real worker in a job, instead of the stand-in.

## 13. The owner's questions

**Decided by the owner, written in, and landed.** The Linux aarch64 builds go into both locks
(2026-12-25, "Yes, both locks (recommended)"). The architecture stop is gone for every observed
serverless machine (decision 8). The lock change is on main.

**Question 1. Does a declared job on serverless job compute start through batten's launcher, which
builds its locked environment at every start?**

What the launcher is:
- batten's stdlib file, pinned in the deployment;
- before each run it builds a venv from the declared install file, from the App's package source,
  with every hash required;
- it starts the unchanged host in it with `python -P`, with no credential of its own.

**A yes accepts this record, and with it two readings of accepted sentences.** Neither sentence is
edited.
- **ADR-024 decision 6, as amended by ADR-025** ("Everything that starts from a deployment calls
  `admit`"). The reading: the launcher is the job's counterpart of the Apps build. It does not call
  `admit`; the host it starts does, against the `databricks-apps` lock. *For an operator:* the
  start check is the App's, unchanged. What changes is who builds the job's environment: batten's
  `launch.py`, deployed with the source, instead of the platform. The operator gives the job's
  principal read access to that folder, keeps it as deployed, and finds a failed install as a failed
  run whose output names the reason, before any of the application ran.
- **ADR-023 decision 4** ("building a second environment at start would install at start"). The
  reading: for jobs, batten pays that cost. *For an operator:* every run installs packages before it
  starts, so each run takes 35 to 72 s longer, and the job's compute must reach the package index or
  the mirror. On a workspace with restricted outbound access, the operator sets the same allowance on
  serverless job compute's network policy as for the App.

- **Yes costs:** 35 to 72 s before every run; the package index or a mirror must be reachable from
  serverless job compute, whose network policy is set apart from the App's; a job that starts jobs
  pays one install per started run.
- **No costs:** a job cannot run in the locked environment on serverless, and this record is not
  accepted. What is left is a folder of every locked wheel installed with `--no-index`, a second
  package source of 61 wheels for each of two targets, refreshed with every lock change; or the job
  only calls the App, which ADR-018 rejects.
- **Recommendation: yes.** It keeps one package source and one start check for the App and the job,
  and its cost is time, not correctness. A job that cannot spare a minute should not be a serverless
  job.

**Question 2. Do you accept that a scheduled firing that stops before the host starts is lost, not
repeated?**
- **What stops a firing now.** The aarch64 stop is gone. What remains is an unreachable package
  index, a machine neither locked Linux target covers, or a platform abort. The likeliest in
  practice is the psycopg OpenSSL abort (section 12): serverless jobs aborted intermittently on an
  OpenSSL self-test inside psycopg's binary build, about half of them, at random, and neither
  experiment hit it.
- **Yes costs:** such a firing is visible only as a failed run whose output names the reason. Batten
  raises no alert of its own; the operator learns of it from the platform's notifications or the run
  list, and starts the run by hand if it matters.
- **No costs:** a repeat. The platform's retries also repeat a run that failed after effects began,
  which breaks ADR-018's at-most-once. A repeat of only the stops before the host would need batten
  to record those stops somewhere durable from the launcher, which has no database: new work and a
  new store.
- **Recommendation: yes**, with `email_notifications` on failure in the task template, which the
  allow-list permits. A stop before the host has no effects, so a lost firing is recovered by one
  manual start, while any automatic repeat risks running an effect twice.

**Question 3. Do operators grant themselves `servicePrincipal.user` on the App's principal?**
- **Yes costs:** whoever holds the role can create a job that runs any code as the App's principal,
  with its database role and its secret-scope access. The holders must be kept to the App's
  operators, and the documentation does not say who holds roles on an App's principal.
- **No costs:** a separate principal for jobs, with its own database role, read access to the
  scope and the folder grant, none of which batten provisions; or an account admin grants the role
  for each operator, each time.
- **Recommendation: yes, for the App's named operators only, never the workspace `users` group.**
  An operator who can deploy the App can already change the code that runs as its principal, so the
  role adds no reach that operator lacks.

**Question 4. Do SD-037 rule 1 ("a Batten host is one Python process", jobs included) and rule 8
("no secondary runtime or application server process beside itself") allow a launcher process,
with a small token server, to run beside the host child for the whole of a job?**

In plain words: on serverless the job is two Python processes. The launcher is batten's own
standard-library file. It builds the environment, starts the host as its child, and answers the
child's sign-in requests on a local address, so the child holds no token. The host is the child.
- **Yes costs:** a reading of accepted rules that name neither a launcher nor a token server, like
  the two readings of question 1. The launcher is a second process with an HTTP server for as long as
  the run; it is unpinned apart from its own digest (decision 2), and it sees the run's credential.
- **No costs:** the child must sign in without the launcher, and every way found of doing that
  holds a copy of a token that ends at its own expiry (experiment 3: Unauthenticated at 120 s) or
  puts a token in a parameter, a file or a pipe (section 8). So the job does not run in the locked
  environment on serverless, and question 1 is moot.
- **Recommendation: yes.** The launcher is batten's own pinned file, runs no application code and
  loads no batten module, and answers only its child. Rule 8 is aimed at a runtime or application
  server that does the host's work, and this does none of it.

**Open with the owner, not asked here:** operator commands in a job. The applications' own step
launchers duplicate this mechanism. A later record settles them after the owner's answers on
ADR-025.

**Design decisions, stated with their risks above:**
- the package source (decision 3);
- the platform SDK import, the unpinned trust base and the one builder (decision 2);
- the sign-in served to the child through the launcher's address, its `expires_on` rule, its
  refusals and the allow-list environment (decision 4);
- the documented operator step (decision 7);
- `--entry-point` kept, and the refusal of any distribution but the declared application's, by
  normalised name (decision 5);
- `job-definitions` as the only writer, with SD-043's removal of `jobs_task` and the queue setting
  (decision 6).
