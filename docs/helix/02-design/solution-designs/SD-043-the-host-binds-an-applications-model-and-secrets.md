---
ddx:
  id: SD-043
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-021
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-028
      kind: informed_by
    - id: ADR-006
      kind: informed_by
    - id: ADR-018
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: SD-002
      kind: informed_by
---

# SD-043: The Databricks host binds an application's model and secrets from the approved documents

**Status**: Accepted (owner, 2026-12-25). Building starts with slice 1 (section 11). This record
changes no code; the other records change as section 10 says.

The decisions in section 4 were taken by the coordinator of this work from the owner's stated
rules: one code path, execution belongs to the host, and an application conforms to the host and
adds nothing beside it. The owner accepted them as they stand. Each decision lists what was not
chosen and why.

## 1. The question

An application that embeds the Databricks host runs as an App, and runs its scheduled work as
workspace jobs under the application's service principal. To start, batten checks a chain of
documents. The anchor is the SHA-256 of `environment.umf.json`. That document pins the application
document, the host document and the release.

The operator approves that chain. The application's code then builds the rest:

- which model serving endpoint each model alias calls;
- the token budget of each alias;
- which secret scope its secrets come from;
- batten's own three secrets;
- the jobs client.

None of these values is in an approved document.

An application on batten today keeps a settings file of its own next to the documents in the
deployment folder. The file holds four values for the application's jobs: a model endpoint, a token
ceiling, an owner-check switch and a secret scope. The application's App takes the endpoint and the
ceiling from two environment names of its own. Batten never reads that file, and the digest covers
neither the file nor the environment names.

The question: what is the smallest change in batten after which an application needs no file or
environment name of its own, and everything the App or a job reads to bind a model or a secret is
in the documents the operator approves?

## 2. What batten does today

The facts below were read in the code at `main` (`b67cfe60`), and checked again at `f7f2ad86`
and `45f10743`. `databricks/` means
`packages/batten-local/src/batten/hosting/databricks/`. Tether means the version that batten pins
(0.4.2).

### 2.1 The job command

`batten-databricks job`, or `embedded.job_main(bindings)` from the application's own entry point,
runs `_job_command.py:job_command` in this order:

1. `_job_settings.apply`. Each task parameter `--setting NAME=VALUE` goes into `os.environ`.
   - Only batten's fixed names are accepted (`NAMES`): the environment SHA-256, the PostgreSQL
     resource, the audit directory, the CA file, the authors, the OTLP endpoint and protocol,
     the client id, `ENDPOINT_NAME` (the Lakebase endpoint) and `PG*`.
   - A name that holds a secret is refused, because anyone who can see a job can read its
     parameters.
2. `_environment.admit`. It loads the documents against `BATTEN_ENVIRONMENT_SHA256`, compares
   `BATTEN_POSTGRES_RESOURCE` with the document, and checks the installed environment against the
   `databricks-apps` lock, the declared wheels and the declared install file (ADR-024).
3. The run request, the audit directory, and `check_entry`.
4. `_job_principal.check_principal`. The workspace must say that the process is the service
   principal in the host document's jobs binding (`runAs`).
5. If supplied, the application's factory is called without arguments; if it returns bindings,
   `jobs_api` and `jobs_task` must both be set.
6. After that, the call to `execute_job` (`_job_command.py`) evaluates
   `connection_for` and reads four values from the environment. With a Lakebase pin,
   `connection_for` calls `LakebaseEndpoint.from_environment` (`lakebase/_endpoint.py`). That
   compares `PGHOST`, `PGDATABASE` and `ENDPOINT_NAME` with the approved pin, refuses
   `PGPASSWORD` and `BATTEN_DATABASE_URL`, requires `PGPORT` to be an integer, and requires
   `PGUSER` to equal `DATABRICKS_CLIENT_ID`.
   - The four values are the ledger key, the manifest authors, the host material and the
     identity key.
   - The factory in the jobs guide sets only `BATTEN_LEDGER_KEY`. The hosting guide, under
     "Jobs over UMF tables", also asks that factory to set `BATTEN_HOST_MATERIAL`. A name that
     holds a secret is not a task parameter, which is why those two are set in the factory.
   - Authors are a job `--setting` (`BATTEN_MANIFEST_AUTHORS`), applied by `_job_settings.apply`
     before `admit` and before the factory.
   - The identity key is not a `--setting`, and the jobs guide's factory does not set it. The
     hosting guide says a job needs it from the same secret as the App.
7. `execute_job`. It builds the bindings through the same functions the App uses
   (`effective_bindings`, `with_ledger`, `with_realtime`, `with_settings`, `compose_capabilities`).

**The App.**
- It takes a built `DatabricksBindings`, not a factory:
  `EmbeddedHost.from_environment(bundle, deployment, bindings=...)`.
- The stock standalone entry passes no bindings. `effective_bindings` supplies authors-only
  bindings when the deployment is composed, has no hooks and its stores plan lists
  `permissions`; otherwise it leaves bindings absent.
- The App runs no principal check. It reads the workspace host from `DATABRICKS_HOST`
  (`_environment.py:verifier_from_environment`).

### 2.2 The model

- **What the release declares.** Aliases only: `{id, purpose?, max_output_tokens?, structured?}`,
  parsed in portable `batten.model` (`_values.py:parse_aliases`), which refuses any other field.
  `max_output_tokens` is optional; without it the cap is 1,024 (`DEFAULT_OUTPUT_TOKENS`). No host
  value caps it.
- **What code binds.** The endpoint, the provider, the `Budget` and the identity mode live in
  `AliasBinding`, inside `DatabricksBindings.model`. Application code builds it with
  `serving_alias(endpoint, budget, limits, workspace=..., identity=...)` (`_model_serving.py`).
  - `limits` is Tether's `ModelExecutionLimits`: response bytes, tool-argument bytes, attempts,
    request timeout and retry delay. It is required.
  - Tether's own defaults are a 5 s timeout, 512 bytes of tool arguments and 2 attempts, too
    tight to be a silent default.
  - `workspace` is the bare workspace host name. It is the base address of every model call, and
    the application must find it itself.
- **The spend counter.** When the stores binding lists `model`, `model_binding` replaces the spend
  counter with `PostgresSpend`, so every instance and every job share one count.
- **Identity.** An agent needs its alias bound with identity `caller` (`_agents.py`), which sends
  the signed-in person's token. `Serving.__init__` checks the agent identity at App construction.
  `complete` refuses a `caller` alias at call time (`model/_client.py`), including in jobs. Both
  refusals fail closed.
- **A second home for the same numbers.** An agent's model calls are limited by a second
  `ModelExecutionLimits`, `AgentBindingConfig.model_limits` (`batten/tether/_runtime.py`). It is
  one value for every agent alias, because Tether's client takes one.
- **The context window.** The application builds Tether's `ContextConfig` itself (field
  `AgentBindingConfig.context`). Its `limits` map holds, per alias, a `ModelLimits`:
  - `profile_id` and `revision`, both required;
  - the window size;
  - `output_tokens`, which repeats the alias's `max_output_tokens`;
  - a safety margin.

  Decision 7 proposes using the bound endpoint as `profile_id`.
- **How Tether uses the profile id.** A stored summary records the profile id and revision it was
  made under. When they differ from the current ones, Tether skips that summary and builds new
  ones (`engine/context/catalog.py:compatible`). It refuses only a plan that names an incompatible
  summary (`context/validation.py`).
- **What the ledger request carries.** The request for a model is `model/alias/<id>`, with params
  `structured` and `max_output_tokens` (`capabilities/_declared.py`). The request for a secret is
  `secrets/use/<purpose>`. **No request key carries the endpoint, the workspace host or the
  scope.**

### 2.3 Secrets

- **Application secrets.** The release declares secret purposes (CONTRACT-028). On Databricks the
  binding, purpose to key plus the source, is `DatabricksBindings.secrets`, built in code. Batten
  ships the source (`secrets/databricks.py:DatabricksScopeSource`), but no document names a scope.
- **Notification keys.** The stores binding's `notify` settings in the host document already name
  the secret **keys** of the notification channels. They are read through the code-built
  `bindings.secrets.source` (`_capabilities.py:notifications`, `_notify.py`). So the key names are
  approved, but the scope they are read from is not.
- **Batten's own three secrets, in the App and the job.** They come only from the environment:
  - `BATTEN_LEDGER_KEY`, when the stores list `permissions`;
  - `BATTEN_HOST_MATERIAL`, when the deployment serves UMF tables;
  - `BATTEN_IDENTITY_KEY`, for a shared installation.

  An app-data binding with a stored connection address (`connection: dsn`, no Lakebase pin) also
  needs `BATTEN_DATABASE_URL`, in the App and in every job (`_relational.py:connection_for`). With a
  Lakebase pin, that name is refused (`lakebase/_endpoint.py`).

  The App gets them from App secret resources. Serverless job compute has no environment
  variables, so in a job the application's factory reads them from a scope and writes them into
  `os.environ`.
- **Batten's own secrets in the operator's tools.** The approval App (`approval.py`) and the
  `permissions` command (`_permissions_cli.py`) read `BATTEN_LEDGER_KEY` from the environment.
  The approval App loads no deployment documents. The `permissions` command loads them only for
  `approve-release`, and only for the release's id and digest; it still reads the ledger key and
  `BATTEN_DATABASE_URL` from the environment. Provisioning takes the identity key by
  `--identity-key-file` or `--identity-key-secret` (`_data_commands.py`).
- **The local host.** It already binds secrets from a typed operator profile
  (`hosting/local/_profile.py:_secrets`): `{purposes: {purpose: key}, directory | databricks_scope}`.
  - It does not check that the bound purposes are the declared ones.
  - The bundled local host passes no workspace client, so `databricks_scope` is refused there.
  - `FileSecretSource` reads one key as one file name directly in its directory. A key cannot name
    a path below it.

### 2.4 Authors, policy and approvers

- `DatabricksBindings.authors` and `.policy` come from the code that builds the bindings. Neither
  value is in an approved document.
- **The environment's author list.** `BATTEN_MANIFEST_AUTHORS` is read at start in the App, the
  job and the standalone App (`_environment.py:authors_from_environment`), and
  `_capabilities.py:effective_bindings` applies it:
  - with no bindings, it supplies authors-only bindings when the deployment is composed, has
    no hooks, and a stores plan lists `permissions`; otherwise it leaves bindings absent;
  - with bindings that set no authors, it fills them;
  - with bindings that set authors too, the two lists must name the same principals, compared
    without letter case, or the start is refused;
  - each entry must be a principal, `user:<address>` (`permissions/_principal.py:principal_problem`),
    or the start is refused.
- **The stop on an author approving their own release is still off,** for that revision's whole
  life, when neither the bindings nor the variable name authors. Neither value is in an approved
  document, and nothing requires either.
- At start the host warns when the configured authors differ from those recorded for the revision,
  because only a new revision takes new authors (`_capabilities.py`, after the submit).
- Decision 10 replaces the variable and the field with the document.
- **Authors stop self-approval.** The ledger refuses an approver who is an author or the requester,
  compared without letter case (`permissions/_ledger.py:_authorize`, `fold_principal`).
- **The first submit of a revision fixes its authors for good.** Request ids leave the authors out,
  and only new ids are recorded. A wrong or empty list on the first start of a revision removes
  the stop for that revision's whole life.
- **The policy** sets automatic decisions, grant lifetimes and `max_open` at submit. Only
  `LOCAL_POLICY` is refused on a deployed host. Approvals made through the operator command use
  batten's `Policy()`.
- **The approver's identity is typed text.** The approval command takes the approver with `--as`.
  Whether that should be an authenticated identity is an open question before the owner, separate
  from this record.
- **The approval App's approvers.** The approval App takes its approvers from a file named in the
  environment, checked against a SHA-256 that is also in the environment
  (`BATTEN_APPROVERS_FILE`, `BATTEN_APPROVERS_SHA256`). Neither is in the deployment's chain.

### 2.5 `people`

- A job asks whether a person is still admitted with `context.person(subject)`, declared as
  `people` (CONTRACT-021, rule 5). The ledger request is `people/read/roster`.
- **Three answers:**
  - `None`: not admitted;
  - a `Person`: admitted, with roles that may be incomplete;
  - `not_known`: the roster can never say. This is the answer when the deployment admits people
    by workspace group or by invitation, and the subject is not on the pinned roster
    (`databricks/_people.py:PinnedRoster`).
- **The invitation is answered in the App only.** A job composes without the invitations
  (`_job.py:run_job` calls `hosted_execution`, which passes no served state), so the roster has no
  invitation lookup there. An invited person who is not on the pinned roster gets `not_known` in a
  job.
- **One code for every refusal.** An absent, pending, denied, revoked or expired grant, and an
  unreadable ledger, all reach the application as `permission_denied`. `people` does not use the
  `_CODES` map (`permission_revoked`, `permission_expired`) that other capabilities use.
  `permission_pending` exists in CONTRACT-027, but not for `people`.
- The jobs guide says that a refused answer fails the run and is never read as "not admitted".

### 2.6 Files in the deployment folder

- `load` reads only named files:
  - the three documents;
  - in standalone mode, the renderer files;
  - for a non-table release, the worker and the install plan;
  - the declared install file, by path and hash.
- Nothing lists the folder. The start check walks `site-packages`, not the folder, and refuses any
  `sys.path` entry outside the standard library and `site-packages`. So a file in the folder can
  only ever be data, never imported code.
- ADR-024 decision 4 (accepted) makes the deployment the control: "deploy the prepared source
  unchanged". Its file-by-file comparison of the uploaded source with the prepared folder is the
  operator's deploy step, and it is not built.
- An embedded application's own page files are not pinned. Batten pins `app.js` and `app.css` only
  in standalone mode.

## 3. Who can change what, and what stays outside

| Who | What they can change today without a new approval | After this record |
|---|---|---|
| Whoever can write the deployment folder | A file the application reads (endpoint, budget, scope, owner-check switch). An embedded application's page files | Changing a document changes the digest, and the App and the job then refuse to start. Neither batten nor a conforming application reads a file there that preparation did not write. Page files: unchanged (section 7) |
| Whoever can edit the job definition, or the App's configuration | The digest anchor, the `--setting` values (CA file, authors), the task template, and the application's own environment names (endpoint, budget) | The anchor, the CA file and the task template: unchanged. Authors leave the parameters. The application has no environment names left **for the model, its secrets, batten's keys, the jobs client or the authors**. Environment names of its own for other things, such as its own reviewers or paths, are outside this record. The workspace host is compared with the document (decision 12) |
| The approver in the ledger | Whether the release may use an alias, a secret purpose, or the roster | Unchanged. The grant covers the **use** of an alias or purpose, not which endpoint, workspace or scope it is bound to |

**What stays outside the chain after every slice.** No one should read this change for more than it
is.

- **The anchor itself.** `BATTEN_ENVIRONMENT_SHA256` is a task parameter and a line of the App's
  configuration.
  - "Covered by the operator's approval" means covered as far as the job definition and the App's
    configuration are protected.
  - Someone who can edit the job definition and also write a folder can point a job at a document
    set nobody approved.
- **The App's identity verification mode** (`BATTEN_IDENTITY_VERIFICATION`) and its origin
  (`BATTEN_APP_ORIGIN`).
- **The task parameters' CA file** (`BATTEN_LAKEBASE_CA_FILE`), which replaces the trust root for
  the database connection. Also the telemetry endpoint and protocol (`BATTEN_OTLP_*`), the audit
  directory and `PGPORT`.
- **The task template:** compute and libraries.
- **The approval App's approvers file and its digest**, both from the environment.
- **The bootstrap workspace credential.** It is the platform's own, and it is what unlocks the
  scope (decision 5).
- **An embedded application's own page files** (section 7).
- **The operator's tools' own reads of batten's keys** (decision 5).
- **An application's own environment names for things this record does not bind,** such as who
  reviews its content or where a repository lives.
- **Application code that goes around batten's entries, imitates a workspace or calls the
  platform's client directly,** on the App route or the job route. It runs inside the host's
  process and skips the start check. The release review and the approval are the control for it.

The endpoint, the workspace host and the scope are approved by whoever pins the digest, not by the
ledger's approver. That is why preparation must show them (decision 11).

## 4. Decisions

### Decision 1. One path

On the Databricks host, the host document is the only source of the model binding and the secrets
binding.
- No form built in code beside it.
- No "document if present, otherwise code".
- No zero-argument factory kept for a release.

The break is taken once. Every deployment is prepared again, which gives a new digest and so a new
approval.

*Not chosen:*
- **An optional binding with the code path kept.** It keeps two paths forever.
- **One release of overlap.** Batten is pre-1.0, and an overlap is exactly where an application
  quietly falls back.

### Decision 2. Batten builds; the application receives nothing to look up

Batten builds the model binding, the secrets binding and the jobs client itself. One function
serves every entry point: the embedded App, the stock standalone App and the job.

**What leaves the code.**
- `DatabricksBindings` loses `model`, `secrets`, `jobs_api`, `jobs_task`, `authors` and `policy`.
  Setting them is then a type error, not a runtime refusal.
- `serving_alias` leaves the public interface.
- `job_main` and `EmbeddedHost.from_environment` keep their signatures.
- **`EmbeddedHost.from_environment` is the only public way into the embedded host.**
  - Today the direct constructor, `EmbeddedHost(deployment, database, ...)`
    (`embedded.py:EmbeddedHost.__init__`), takes from application code the database, the
    verifier, the bindings, the ledger key, the host material, the identity key and the authors.
    It runs no start check.
  - So a deployed App could go around decision 5 and slice 1 with no fake at all.
  - The constructor becomes private. Only `from_environment`, which runs `admit` and so the start
    check, and the test support reach it.

**What the application's code keeps.** Only what is really code:
- hooks and `execution`;
- transports;
- the egress, ontology, governed, storage, graph and messaging providers;
- `agents`;
- one value of model execution limits (decision 7).

The code cannot set an endpoint, a budget, a workspace or an identity.

**The jobs client.** It is the workspace's jobs API, as the process's own identity, built from the
workspace client that batten already builds for the principal check. Its task factory refuses to
create definitions; creating them stays with `job-definitions`.

**What `from_environment` does not carry.** The private constructor also takes `liveness`,
`realtime_keepalive` and `limits`. `from_environment` sets the parts of `limits` that the
environment carries (`store_connections` and `agent_connections` from the connection budget, and
`token_seconds`) and takes nothing else: not `liveness`, not `realtime_keepalive`, and not
`max_concurrency`, `timeout_seconds` or `admission_seconds`. Nothing outside batten's tests sets
them. A deployed embedded host uses their defaults; this record adds no way to change them.

**Tests, batten's and an application's.** An application tests its own host, and today its harness
puts batten's keys into the environment, or hand-writes the documents with batten's private
helpers. After this record, tests use a public fake **platform** and batten's own preparation, not
a second way to bind or a second writer of documents.

- **Where it lives.** Everything below ships in a distribution of its own,
  `novirhiza-batten-testing`, with one module, `batten.testing`. That is the only name: the fake is
  `batten.testing.FakeWorkspace`. The distribution lives under `packages/` in batten's repository,
  so an application that pins batten by git revision installs it the same way, by subdirectory. It
  is in neither lock. `from_environment`, `job_main` and the stock entries take no fake. The private
  constructor is reached from outside batten's main distribution only by the test support. The
  new package takes the `novirhiza-` spelling. The eight existing packages keep their `novirhyza-`
  names here until a separate rename.
- **The test host entries.** `batten.testing.embedded_host(bundle, deployment, digest, *,
  workspace, ...)` and `batten.testing.run_job(bundle, deployment, digest, *, workspace, ...)` take
  the bundle, the deployment folder and the expected digest, as the real entries do through the
  environment, and call batten's `load` themselves. They do not take documents, bindings, keys or
  authors from the test. They also accept `liveness`, `realtime_keepalive` and `limits`, for batten's
  own tests.

**What the test support provides, and what it does not:**

| Need | Provided? | How, or what a test does instead |
|---|---|---|
| A test's prepared documents | Yes | `batten.testing.prepare(...)` runs preparation's own code (below) into a folder and returns the bundle, the folder and the digest |
| Scope reads for the bound scope | Yes | `FakeWorkspace(host, secrets={key: value}, ...)`; it answers only for the scope the documents bind |
| Serving calls to the bound endpoints | Yes | `FakeWorkspace(..., models={endpoint: backend})`, with a scripted backend |
| The principal check | Yes | `FakeWorkspace(..., principal=...)` |
| The signed-in person's own read (groups), made by the verifier | Yes | `FakeWorkspace(..., people={token: Person(user, groups)})`; the verifier the test entries build reads it, so a test no longer patches the verifier |
| The jobs API | Yes | The fake records the calls; the task factory refuses definitions, as in production |
| Provisioning the stores | Yes | `batten.testing.provision(deployment, database)`, the same code as `stores-migrate --provision` |
| Approving requests | Yes | `batten.testing.approve(deployment, database, workspace, requests=...)`, signing with the ledger key the fake serves for the bound scope, so the host reads the same key back |
| The bindings batten builds, without a host | Yes | `batten.testing.bindings(bundle, deployment, digest, workspace=...)` returns the built model, secrets and jobs bindings: the derived alias identity, the jobs client and its refusing task factory |
| An in-memory store family | No | A test that serves requests or touches a store uses PostgreSQL |
| A way to set a binding directly | No | A test changes its preparation inputs and prepares again |

The serving, bound-scope and jobs rows arrive with slices 2, 3 and 4; the rest with slice 1 (section
11). Until slice 3, `approve` and the host read the ledger key from the test's environment.

**PostgreSQL.** The test host entries need PostgreSQL: the host they start opens the stores, the
ledger and the audit record. `provision` and `approve` need it too. A test without a database can
still check:
- preparation's output and printout, with `prepare`;
- `load` and its refusals: a missing or ambiguous binding, a workspace host that does not match, a
  collision of keys, a changed digest;
- the bindings batten builds, with `bindings`: alias identity, the scope and keys read, the jobs
  client and the refusal to create definitions.

It cannot serve a request or run a job.

**One writer of documents.** Preparation is a repository script today,
`scripts/prepare_databricks_app.py` (495 lines), with its helpers `scripts/app_install.py` and
`scripts/prepare_postgres_install.py`, built on batten's private `_deployment`, `_relational`,
`_stores_binding` and `_channels` modules. An application cannot call it from an installed batten.
- Its core (reading the inputs, building the bindings, writing the documents, the install file and
  the operations, and computing the digest) moves into an installed private module of the main
  distribution, `batten.hosting.databricks._preparation`.
- The script keeps its name, its arguments and its output, and becomes a thin command over that
  module. ADR-024's text, which names the script, stays true.
- `batten.testing.prepare` calls the same module. There is no second writer.
- Slice 1 makes the move. It costs about 450 lines, almost all moved rather than new, and changes
  no output.
- It is not an operator command. It adds nothing to ADR-025's lists of commands, and it still
  calls only `load` and runs in a build environment, as ADR-024 decision 6 says. Making
  preparation an installed command is left to the owner (section 12).

**The control is the start check that already exists.** ADR-024 decisions 3 and 5 refuse an App or
job process that has a distribution installed that is neither locked nor the one declared
application wheel. In an App, the declared install file cannot even install it. No lock widens,
and no accepted text changes.

**What a test process does about the start check.** A test environment has the test support
installed, and the real entries always run the check, so tests do not use the real entries. The
test entries call `load`, which checks the documents and the digest but not the installed
environment. That is the split ADR-024 decision 6 already makes for preparation, which calls only
`load`.

**What this guarantees, and what it does not.**
- It stops a deployment that carries batten's test support.
- The control is the start check, which batten's entries always run: `from_environment` on the App
  route, `job_main` and the stock command on the job route.
- Application code that goes around batten's entries on purpose skips it, on either route: an App
  whose own code builds the host around `from_environment`, or a job whose own entry point goes
  around `job_main`. That code runs inside the host's process. The release review and the approval
  are the control for it, as they are for any direct use of the platform's client.

**One more distribution to build.** Batten builds it with the others, at the same version. A
release builds it and attaches its wheel and sdist to the GitHub release, so applications install
it from there, pinned by hash, for their own tests. It is not published to the package index yet:
the publish matrix stays at eight legs until the owner registers a trusted publisher for it.

*Not chosen:* **a second layer that refuses the test support where the platform marks a process as
an App or as job compute.**
- It would rest on environment variables that application code can delete before the test support
  is imported.
- Whether serverless job compute sets such a variable at all is not known.
- With the constructor private, a conforming application has one way in, and the start check
  always runs there. The second layer would catch only an accident in an application that already
  goes around batten's entries.

**The release's operations.** An application may keep reading the manifest of the bundle it was
started with, to choose its own hooks and settings. The bundle is pinned and admitted, so that
read is inside the chain.

*Not chosen:* **handing the factory a read-only view** of the application id, the workspace host,
the operations, the built model and secrets, and a jobs client.
- The application needs none of these once batten builds the bindings.
- Handing back built bindings invites code to wrap or rebuild them.
- A raw jobs client is wider than anything else the application is given.

**Consequence: the stock standalone host.** Through the same function, it builds its secrets binding
from the document. `effective_bindings` changes with it.
- The standalone host takes no code, so it has no model execution limits (decision 7). It therefore
  refuses, at load, a release that declares `model`.
- The outcome does not change: the standalone host refuses such a release at start today too.
  With no bindings, `check_bindings` refuses a composed release. With the authors-only bindings,
  composition refuses a declared alias with no binding as `capability_unavailable`. The refusal is
  only found earlier, at preparation, so nobody loses a service they had.
- When limits have a declared home (decision 7, not chosen), the standalone host can serve the
  model too.

### Decision 3. One binding per requirement, found by requirement

The host document gains a binding for the requirement `model` and one for `secrets`, shaped like
the jobs bindings: the consumer, the requirement id, a provider, a resource and `settings`.
- The model binding's `resource` names the workspace host (decision 12).
- The secrets binding's `resource` names the source: `databricks-scope:<scope>` on Apps and jobs,
  or `directory:<absolute path>` on a container platform (decision 4).
- The loader finds each binding by its requirement, not by its position. `_declared_bindings`
  counts positions today and must change.

```json
{"requirement": "model", "provider": "batten.model.databricks-serving",
 "placement": "in-process", "ownership": "borrowed",
 "resource": "databricks-workspace:workspace.example.invalid",
 "settings": {"model": {"aliases": {
   "screening": {"endpoint": "example-endpoint", "tokens": 100000},
   "assistant": {"endpoint": "example-endpoint", "tokens": 400000, "windowSeconds": 86400}}}}}

{"requirement": "secrets", "provider": "batten.secrets.databricks-scope",
 "placement": "in-process", "ownership": "borrowed",
 "resource": "databricks-scope:example-scope",
 "settings": {"secrets": {"purposes": {"crm-api": "crm-token"}}}}
```

Both also carry `consumer`, as every binding does. `windowSeconds` is optional, with batten's
default of 86,400 seconds.

**One bend.** The secrets binding is required whenever anything in the App or the job reads a
secret:
- a declared purpose;
- a notify key;
- one of batten's own keys (decision 5).

When the release declares no `secrets`, the binding carries `purposes: {}`. Its requirement id is
still `secrets`, not a new name.

*Not chosen:*
- **One binding with an invented `capabilities` requirement.** CONTRACT-004 binds per consumer and
  requirement, and the release declares no `capabilities`.
- **The scope in `settings`.** CONTRACT-004 calls `resource` the opaque binding id, which is what a
  scope is.
- **Batten's own scope in a second binding.** That would be a second source for the same kind of
  value.

### Decision 4. One shape across hosts and platforms

**Secrets.** The binding's `settings.secrets` uses the local profile's shape and parser: `purposes`,
a map from purpose to key.
- The parser moves out of `hosting/local/_profile.py` into one shared place.
- The source comes from the binding's `resource` on Databricks, and from `directory` or
  `databricks_scope` in the local profile.
- The parser gains the check it lacks, on both hosts: every declared purpose is bound, and nothing
  else.

**Directory sources.** For a `directory:` source, a key is a relative file path below that
directory.
- A key resolves inside the directory, never with `..`, never absolute.
- This fits a platform that mounts all secrets into one directory, and also one that mounts each
  secret at a path of its own below a common root.
- `FileSecretSource` gains this, under the same rule.

**On the container platform of SD-038:**
- `directory:` is the secrets binding's resource.
- `databricks-scope:` is refused there. Its principal's secret would then read the identity key
  too, so one leaked secret would reach what SD-038 keeps apart by holding the identity key as a
  separate secret.

**Model.** The shape is defined once, `{aliases: {<alias>: {endpoint, tokens, windowSeconds?}}}`, so
that the local profile can take the same section later. This record does not build the local side.

*Not chosen:* **a Databricks-only field set** (for example `scope` beside `databricks_scope`). It
means two parsers for one shape.

### Decision 5. In the App and the job, batten's own secrets come through the bound source only

**In the App and in the job,** batten reads the ledger key, the host material and the identity key
through the secrets binding's source, as the process's own identity, and keeps them in memory.
- They never pass through the application's code, and never through the environment.
- An App or job process whose environment sets `BATTEN_LEDGER_KEY`, `BATTEN_HOST_MATERIAL`,
  `BATTEN_IDENTITY_KEY` or, under a stored address, `BATTEN_DATABASE_URL` is refused at start, so that the old route cannot linger unseen.
- The App's secret resources for these three go away. The App's service principal needs `READ` on
  the scope instead. The operator grants it once, with the workspace's secret ACL, the same grant
  the jobs' principal needs when both run as one principal.

**Each key's name lives in the binding that needs it,** because the key is required exactly when
that binding says so:
- The ledger key is named in the stores binding's settings, as `secretKeys: {ledger: "<key>"}`. It
  is required when the stores list `permissions`.
- The host material and the identity key are named in the app-data binding's settings, as
  `secretKeys: {hostMaterial: "<key>", identity: "<key>"}`. They are required when the binding
  serves tables or is shared.

- **Stored connection address.** Where the app-data binding uses a stored connection address
  (`connection: dsn`), its key is named beside the others as `secretKeys.database`. It is read
  through the bound source, and `BATTEN_DATABASE_URL` is refused in the App and the job like the
  other three names.
  - With a Lakebase pin there is no stored address. `secretKeys.database` is refused, as the pin
    already refuses the environment name.
  - The open question about stored passwords may remove this key later. Nothing else in this
    record depends on its answer.

`load` refuses a missing or extra key name. It also refuses an application purpose or a notify key
that names one of batten's keys. Otherwise an operator could hand the ledger key to the application
through `secrets`.

**The one input outside the binding** is the bootstrap workspace credential: the platform's own
credential, which reads the scope and so cannot come from it.
- On Apps, the platform injects it.
- On the container host it is read as a variable or a file (SD-038).
- In a job it is the compute's ambient identity.

**Readers that remain.** These are the operator's tools, which do not take batten's keys from the
deployment documents (`approve-release` loads them only for the release's id and digest):
- the approval App;
- the `permissions` command;
- provisioning's identity key options.

They keep their current inputs in this record, and any step script that feeds them is unaffected.
**An operator's approval step does not change:** the `permissions` command and the approval App
take the ledger key as they do today.
They should follow once operator commands are tied to the admitted deployment. That is open work on
the approval command and not part of this record.

*Not chosen:*
- **All three under a `host` section of the secrets binding.** It works, but it mixes batten's keys
  into the application's binding, and the refusals then depend on a section rather than on the
  binding that needs the key.
- **An environment or `NAME_FILE` reader beside the binding** (draft PR 315). Serverless jobs have
  no environment, so only a bound source works for both host processes. A second reader is a second
  path.
- **Moving the operator's tools now.** They do not take batten's keys from the documents. Tying them
  to the deployment is its own piece of work.

### Decision 6. The alias's identity is derived

- An alias that the release's `agents` use runs as the person (`caller`). Every other alias runs as
  the application. Neither the operator nor the release writes it.
- This stays within CONTRACT-024's accepted amendment: "the host sets the mode; the application
  never does".
- "An alias that is both" cannot be detected at load, because the release does not say which code
  calls `complete`. The existing refusal of `complete` on a `caller` alias covers it at call time,
  and it fails closed.
- A job holds no person's token, so it can never use an agent's alias.

*Not chosen:*
- **An operator field `identity`.** It is a knob batten can derive, and a wrong value only adds a
  refusal case.
- **A release field.** No use for a non-agent `caller` alias exists yet. Add one when it does.

### Decision 7. Execution limits stay the author's constants in code, in one home

**The one home.** The application gives one `ModelExecutionLimits` as
`DatabricksBindings.model_limits`.
- It is required when the release declares `model`. Batten supplies no silent default: Tether's own
  are too tight, and a default here would be a number nobody chose.
- The value is a constant in the application's wheel, so the wheel pin (ADR-024) covers it.

**What batten does with it.**
- Batten passes the value to every alias it builds, agent aliases and others alike.
- Batten also passes it to the agent binding as Tether's client limits.
- `AgentBindingConfig.model_limits` is removed, so the same numbers have one home.
- No application repeats `max_output_tokens` in code. Batten takes each alias's output cap from
  the release's declaration, or 1,024 when none is declared.

**The agent's context profile, exactly.**
- The application gives the window sizes only. `AgentBindingConfig.context` becomes a batten type
  with Tether's `ContextConfig` fields except `limits`. In place of `limits` it has
  `windows: {alias: ContextWindow(context_window_tokens, safety_margin_tokens)}`.
- From these values batten builds Tether's `ModelLimits` for each agent alias:
  - `profile_id`: the bound endpoint;
  - `revision`: the first 12 hex digits of the SHA-256 of the window, the safety margin and the
    output cap;
  - `context_window_tokens` and `safety_margin_tokens`: as given;
  - `output_tokens`: the declared cap.
- When the operator changes the bound endpoint, or the author changes a size, the profile or
  revision changes. Tether then skips summaries made under the old profile and builds new ones.
- The application never names an endpoint.

**A limit this leaves.** The context window size stays in the application's code, while the
operator chooses the endpoint in the host document. A smaller model, bound later, would overflow
without a check. This is true today too, but after this record the two values sit in different
documents. The hosting guide must state the window that a release assumes, and the operator must
bind an endpoint at least that large.

*Not chosen:*
- **Limits declared per alias in the release**, beside `max_output_tokens`. This changes
  CONTRACT-024's portable version-1 declaration and `ai-model.schema.json` for every host. It
  leaves open:
  - the defaults;
  - whether the limits enter the `model/alias/<id>` request params, and so change every request
    id and grant;
  - whether the local host honours or refuses them;
  - fixed batten maxima.

  It can be made later, as a contract amendment of its own. The standalone host can then serve
  the model too.
- **The operator sets them in the host document.** They describe what the author's code needs
  (for example the size of a tool argument), not a cost.
- **A map of limits per alias in code.** Tether's agent client takes one value for every agent
  alias. Add a map when an application needs different limits for different aliases.

### Decision 8. A refused `people` call fails the run; `not_known` is an answer

A job's `people` call that is **refused** is an error.
- The run fails.
- The refusal is never read as "not admitted" or as "not checked".
- Never run without the check.

`people` should report each refusal apart, as other capabilities do, so that the failure tells the
operator what to do: approve, re-approve, or look at the ledger.
- `permission_pending`;
- `permission_revoked`;
- `permission_expired`;
- `unavailable`, for a ledger it cannot read.

**`not_known` is an answer, not a refusal.** It means the roster cannot say.
- The application treats the person as not confirmed and skips the work for them.
- Consequence: on a deployment that admits people by workspace group or by invitation, scheduled
  work for a person admitted only through a group, or only by invitation, is skipped until a job
  can answer for them.
- This record states that limit and changes no behaviour for it. Answering for such people in a job
  is later work of its own.

An operator who does not want the lookup stops the schedule, or ships a release that does not
declare `people`.

*Not chosen:* **skip the run with a distinct recorded code on a refusal.**
- It keeps the guarantee that nothing runs unchecked.
- But a lapsed grant or an unreadable ledger then shows as a quiet series of skips behind
  successful runs. A visible failure is better.

### Decision 9. Notify keys come through the bound source

Whenever a secrets binding is present, the notify keys of the stores binding are read through its
source, also when the release declares no purposes.

### Decision 10. Authors and the ledger policy come under the approval

This is a slice of its own, and the first (slice 1).
- **Authors are required.** They come from the environment document, as a list of principals,
  written by preparation from `--authors`.
  - Preparation has no default for `--authors`. Leaving it out is refused, so the list cannot be
    empty because something was forgotten.
  - An empty list is allowed only in an explicit form, `--no-authors`, which cannot be produced by
    leaving something out. The document then carries `"authors": []`.
  - With an empty list, preparation prints next to the digest that no authors are named and that
    the stop on an author approving their own release is off for this deployment. **With an empty
    list the control is off.**
  - The empty form exists so that one person can rehearse a deployment, visibly. A standing
    deployment names its authors.
- **The authors' form.** They are written in the same principal form that the approver gives with
  `--as`, for example `user:<email>`. Batten already checks that form at start and at `--as`
  (`principal_problem`), and compares the two without letter case (`fold_principal`). Whether the
  approver's identity is authenticated is open before the owner and separate from this record.
- **`BATTEN_MANIFEST_AUTHORS` is refused** at start in the App and the job once the slice lands,
  as decision 5 refuses the secret names, so the old route cannot linger. It also leaves the job
  settings names (`NAMES`). It is read nowhere else today: not by the local host and not by an
  operator command. After the slice it is gone everywhere.
- **Main today** honours the variable when an application's bindings set no authors, and refuses
  two different lists given together (section 2.4). The slice removes both together with the `authors`
  field. With the field gone, there is nothing left to differ.
- **Policy.** It is batten's default `Policy()` on a deployed host. The factory field goes.

*Not chosen:* **an optional list, empty by default.** Forgetting it would silently turn the control
off, which is today's fault.

**What this control can stop:**
- An author approving their own release by mistake.
- An author approving it on purpose, when the author does not write the documents and cannot edit
  the job or App definition.
- A first start that fixes an empty author list because a parameter was forgotten, or because
  whichever process happened to submit first carried none.

**What it cannot stop:**
- An operator who is also an author and prepares the documents. They can leave themselves out.
- Anyone who can type another person's name at the approval command. The approver is typed text
  today (section 2.4). Until the approver's identity is authenticated, authors keep honest people
  apart; they do not stop a hostile one.
- A change of authors after a revision's first submit. The first submit fixes them, so a new list
  needs a new release revision. A new list also changes the digest, so it needs a new approval.

*Not chosen:* **authors in the release.** The author would write the list meant to stop the author.

### Decision 11. Preparation shows what is pinned

- Preparation prints each binding next to the digest:
  - the authors, in every case, or that none are named and the stop is off;
  - the workspace host;
  - the endpoint and budget per alias;
  - the secret source;
  - the key names.

  The person who pins the digest then sees what they pin.
- A budget must be a positive integer, and `windowSeconds`, when given, a positive number.
- No ceiling in the host's limits. The budget is already the operator's own ceiling, in the same
  document and written by the same person, so a second number adds nothing.

### Decision 12. The workspace host is pinned and compared

The model binding's `resource` names the bare workspace host. At start, batten compares the
process's workspace host with it and refuses a difference, the way the Lakebase pin compares the
database host today.
- **App:** `DATABRICKS_HOST`.
- **Job:** the host of the workspace client that batten builds for the principal check.

The same client makes the scope reads and the jobs calls, so one comparison covers every workspace
call batten makes in that process.

**Why.** The workspace host is the base address of every model call, and an agent's call carries
the person's own token. A wrong host would send people's tokens and content elsewhere.

Both processes can be compared, and nothing stays outside here. On Apps and on serverless jobs the
platform sets the value, so the comparison catches a changed configuration, not a platform that
lies.

*Not chosen:* **leaving the host to the process's configuration**, which is what section 2.2
describes today.

## 5. What each process does after the change

**At load (prepare, App start, job start):**
- Find the `model` and `secrets` bindings by requirement.
- Model:
  - every declared alias is bound, and nothing else;
  - the endpoint matches the serving-endpoint name pattern;
  - the budget is positive.
- Secrets:
  - every declared purpose is bound, and nothing else;
  - the source matches the platform (`databricks-scope:` on Apps and jobs, `directory:` on the
    container platform);
  - the keys match the source's patterns.
- Batten's own keys are named where needed, and no purpose or notify key names one of them.
- Unknown fields are refused.

**At start, in the App and the job:**
- Refuse batten's three environment names.
- Compare the workspace host with the model binding's resource.
- Read batten's own secrets through the bound source.
- Build `ModelBindingConfig`:
  - the derived identity;
  - the application's `model_limits`;
  - the declared output caps;
  - `PostgresSpend`, when the stores list `model`.
- Build the agent context profiles from the application's windows.
- Build the `SecretsBinding`, the notify binding over the same source, and the jobs client.

One function does this for every entry point.

**The application's code** returns hooks, `execution`, transports, providers, `agents` with window
sizes, and `model_limits`. For the model, its secrets, batten's keys, the stored connection address,
the jobs client and the authors, it reads no environment name, no settings file and no scope.

## 6. What an application changes

A step that an application has already taken is listed so that the list is complete, not as work
outstanding.

### What every application changes

**Its build and CI.** From slice 1 on, every run of preparation passes `--authors` or
`--no-authors`; a run that passes neither is refused. That includes an application's own build and
any CI test that runs preparation.

**Its App's build function.** An App that wraps `from_environment` in a build function of its own
splits it in two: one function makes the host (`from_environment` in the App), and one wraps a
host it is given (the application's routes, middleware and lifespan). A test then passes in the
host from `batten.testing.embedded_host` and wraps it with the same code. The App's start line
does not change. In an App this is about fifteen lines.

**Its tests.**
- `novirhiza-batten-testing` joins the application's development dependencies, at the same
  version as batten, or at the same git revision and subdirectory for an application that pins
  batten by revision. It never joins the App's or the job's install.
- Tests that assert fields batten will own (the model alias's identity, the jobs client, the task
  factory) are rewritten against the test support: `bindings` without a database, the host entries
  with one. That is more than moving keys out of the environment, because the test no longer
  builds those fields and so asserts what batten built from the documents.
- A harness that hand-writes the documents with batten's private helpers, patches the installed
  check, patches the verifier, or provisions and approves with private classes, moves to
  `prepare`, the test host entries, the fake's person read, `provision` and `approve`
  (decision 2).

**When an application moves.**
- The author line must leave the App's configuration in the same change as the pin move that
  includes slice 1. Otherwise the App is refused at start, because slice 1 refuses
  `BATTEN_MANIFEST_AUTHORS` there.
- An application that moves its pin between slices takes each landed slice's changes at that move:
  slice 1's at the move that includes slice 1, slice 2's at the move that includes slice 2, and so
  on.
- An application may instead wait and move once, after the last slice it needs. Until then the
  variable keeps the author rule on for it, as main honours it today (section 2.4).
- The order of slices does not change for either.

### An application with a settings file of its own

Two steps, with no release that reads both the old and the new form.

**Step 1. Now, without batten** (if not already done).
- The owner check always asks.
- Such an application may already declare `people`. Its file's switch then could never widen
  anything without the ledger grant: switched off meant that every run was skipped.
- Remove the switch from the file, from the chain of flags that carries it, and from the runbook.
- Under decision 8:
  - catch only `not_known`, as "not confirmed", and skip;
  - let every refusal fail the run, with its code.

**Step 2. After batten's slices 2 to 4,** or at each pin move as above. One pull request moves the
batten pin and changes the App and the job together, with the changes every application makes. It
deletes:
- the settings file and the code that reads and checks it;
- the application's own secret-scope reader, and the loop that writes batten's secrets into
  `os.environ`;
- the workspace host lookups, in the job and in the App;
- the application's environment names for the endpoint and budget;
- its `serving_alias` construction, and its per-release choice of aliases;
- the jobs client and the "no definitions" task factory it passes;
- the second copy of its execution limits and of its output cap in the agent binding.

What it keeps:
- It keeps reading its pinned bundle's manifest for its own operations.
- Its `model_limits` constant moves to `DatabricksBindings.model_limits`.
- Its agent binding gives window sizes, and no longer names the endpoint as the profile id.

The job and the App then build the same bindings, apart from the App's `agents` and the job's own
transports.

**Deploy-side changes:**
- The App's secret resources for batten's keys, and the matching environment lines, go.
- The App's service principal is granted `READ` on the scope, once, with the workspace's secret
  ACL. Where the jobs' principal already has that grant and is the same principal, the grant moves
  to the install step, once for both.
- The stores and app-data binding inputs gain `secretKeys`. The key names must match the names the
  install wrote, for example the identity key's.
- Preparation gains the model and secrets binding inputs, and `--authors` or `--no-authors` (from slice 1 on). The
  App's configuration loses `BATTEN_MANIFEST_AUTHORS`.
- The App's start line is the launcher's, if SD-038 has landed by then.

### An application that builds its bindings in code

The batten examples and tests show the shape:
- `serving_alias` in the factory;
- a `SecretsBinding` over a scope;
- `jobs_api` and `jobs_task`;
- `os.environ` writes for batten's secrets.

Such an application:
- removes those fields from its `DatabricksBindings`;
- gives one `model_limits`;
- gives its agents window sizes instead of a `ContextConfig` with limits;
- gives preparation a model binding and a secrets binding;
- drops its environment names and App secret resources for batten's keys (and for a stored
  connection address), and grants its App's principal `READ` on the scope;
- makes the changes every application makes, above;
- prepares again and is approved again.

Its hooks, `execution` and transports do not change. An application that sets none of the removed
fields in code still makes the changes every application makes: its pin, its deploy files, its
release builder's binding inputs, its App's build split, and its tests.

## 7. Files preparation did not write

- ADR-024 decision 4 stays the control. A job reads its deployment folder at every run.
- After this record, neither batten nor a conforming application reads a file there that
  preparation did not write. So building the file-by-file comparison guards nothing new for these
  values.
- **Proposal:** it stays on the ROADMAP item for comparing the deployed source with the prepared
  folder, and that item names the job's folder as well as the App's source.
- **An embedded application's own page files** are not pinned today. A changed script runs in every
  signed-in person's browser with their session. This record does not cover them. The ROADMAP item
  should name them, or a later record can pin a declared page folder, as standalone mode pins its
  renderer.

## 8. Other work in flight

These are requests to each owner. This record edits none of them.

**SD-038 is proposed, not accepted.** Pull request 304 is merged, so the record is on `main`.
Nothing in it is built. SD-039 and SD-040 are proposed too. Draft pull request 315 stays a draft,
and nothing else of SD-038 is started until the owner has decided on the design for hosts outside
Databricks. If the owner accepts SD-038, its owner and draft 315's owner amend them now that this
record is accepted (2026-12-25).

| Pull request | Bearing | Request |
|---|---|---|
| 317 (merged, `d950cd27`): operator credential reads through the secrets resolver, recorded | Slice 3 builds on it (`provider_secrets`, recorded host reads, notify credentials read per send) | None. Slice 3 starts from it |
| 315 (draft, SD-038 slice 1) | Adds `batten.lakebase.read_secret` (`NAME` or `NAME_FILE`) for the same three keys and for the workspace client's secret. Adds a required `platform` field to the host document. Changes the `EmbeddedHost` constructor that slice 1 makes private, and touches the same files as slices 2 and 3 | Return the three key reads to `main`'s plain reads, so that slice 3 moves them into the binding. Keep the reader private, for the bootstrap workspace credential only, and out of `public-api.json` |
| 304 (merged, SD-038, proposed) | The design behind 315 | Amend the record as section 10 says |
| 303 (draft, SD-040, proposed; one release on two hosts) | A second host for the same release needs the same model and secrets shapes | Please take the shapes of decisions 3 and 4 for the second host's document, rather than define new ones |
| 327 (merged, approve a release's expected requests) | Authors decide who may approve | No change needed. After slice 1, which goes first, the authors it checks against come from an approved document |

**Order** (what this list says about draft 315, and item 5, applies if the owner accepts SD-038):
1. SD-043 slice 1 (authors and policy), at once. It is independent of PR 317. It and draft 315
   both change the `EmbeddedHost` constructor: this slice makes it private, and 315 adds
   `platform=` to it and makes `from_environment` require the launcher. Whichever lands second
   rebases onto the other.
2. PR 315, reduced as above, is not a step that slice 3 waits for. Whoever of PR 315 and slice 3
   lands second moves the three key reads. If slice 3 is first, 315 drops its own reader for
   them.
3. SD-043 slice 2 (model), either side of PR 315.
4. SD-043 slice 3 (secrets, `directory:` included), after PR 317 (merged) and slice 1. It does not wait
   for PR 315. It builds the rule for `directory:` keys, uses that rule on the local host, and
   the Databricks host refuses `directory:` by name.
5. SD-038 slices 2 and 3, with slice 3 using the binding.

Without the `platform` field there is only one platform, so nothing has to be asked.

If the owner accepts SD-038, the next two paragraphs apply.

When 315 lands, it connects the refusal of `directory:` to the field. The strict workspace client
of 315 is useful without a container host. If slice 3 needs it to be sure that the App reads the
scope as its service principal, cut it out of 315 as a small pull request of its own and land it
first. If it does not need it, leave it where it is.

PR 315's `platform` field and this record's bindings both force a new preparation and a new
digest. They should ship in one batten release, so that each application prepares and is approved
once. If 315 is not on main when the release is cut, the release does not wait, and applications
prepare once more when the platform field comes.

Guide and example changes in these slices use the launcher's start line.

**The cost to the container host design** (SD-038, if the owner accepts it, on the first-release
path of at least one application), from its designer's note:
- under 60 lines in draft 315;
- about half a day of text in SD-038;
- its estimate unchanged within half a day.

## 9. What needs a workspace

Everything in sections 4 and 5 can be proven locally:
- parsing and every refusal;
- the digest changing with a binding;
- building the bindings from the documents with a fake source and a scripted backend;
- the workspace host comparison;
- the job command end to end with fakes for the principal and the scope;
- App start;
- a clean `os.environ`;
- parity of the two hosts' secrets parser;
- directory keys below a root.

A workspace is needed for:
- a scope read as the service principal from serverless job compute, and from the App with a
  `READ` grant in place of App secret resources (whether an App secret resource already grants
  that read has not been checked);
- a serving call from a job, with the workspace host compared;
- the embedded job entry point itself.

A first run of the embedded job entry point on the dev workspace is under way as separate work. Its
facts are pending and are not assumed here.

## 10. Records that change

Each change is made in the pull request of its slice, with these sentences or close to them.

**No accepted record's text changes:**
- Nobody edits ADR-024 or ADR-025.
- CONTRACT-024's accepted amendment stays true under a derived identity ("the host sets the
  mode").
- CONTRACT-024's version-1 declaration and its schema do not change.
- CONTRACT-028's binding sentence stays true; its note only says where the source comes from.

**CONTRACT-004 (proposed).** Add:

> On the Databricks host, the host document binds each declared `model` and `secrets` requirement
> in a binding of its own, found by requirement. The model binding's resource is the workspace
> host, compared at start. The secrets binding's resource is its source: a secret scope on Apps and
> jobs, a directory on a container platform. The secrets binding is present whenever the App or the
> job reads a secret, with empty `purposes` when the release declares none.

**SD-002.** Replace "Bindings are operator code, not part of the approved descriptors" with:

> The model aliases, the workspace host, the secret source and its keys, the jobs client, the
> authors and the ledger policy are bound by the host from the approved documents (SD-043).
> Operator code supplies hooks, execution, transports, model execution limits, agent windows and
> the egress, ontology, governed, storage, graph and messaging providers.

**ADR-018 (proposed).** Replace the consequence on `job_main` with:

> An application's own entry point hands batten its hooks, providers and model execution limits
> only. Batten builds the model, secrets and jobs bindings from the approved documents and reads
> its own secrets through the bound source. A job's task parameters carry no authors.

**CONTRACT-024, a Databricks note.** No change to the declaration or the schema:

> The host document binds each alias to an endpoint and a token budget (`tokens`, `windowSeconds`),
> on the workspace its resource names. The host derives the identity mode: an alias used by an
> agent is `caller`, every other alias `application`. Execution limits are the host operator code's
> one `model_limits` value.

**CONTRACT-028, a Databricks note.**

> On Databricks the source is the secrets binding's resource: `databricks-scope:<scope>`, or
> `directory:<path>` on a container platform, where a key is a relative path below it. Admission
> refuses an unbound declared purpose, a bound undeclared one, and a key that the host itself uses.

**CONTRACT-021.** Add to rule 5:

> A refused ask fails the run. `people` reports `permission_pending`, `permission_revoked`,
> `permission_expired` and `unavailable` apart. `not_known` is an answer, not a refusal: the
> application treats the person as not confirmed. In a job, `not_known` is the answer for a person
> admitted only by workspace group or only by invitation.

**SD-038 (merged 304, proposed).** By its owner, if the owner accepts the design, from the SD-038 designer's own note:
- **3.6:** "batten's own keys and SD-039's client secret are read through the secrets binding's
  source (SD-043); on the container host that source is a mounted directory (`directory:`)."
- **3.6, the bootstrap credential:** "the only secret read outside the binding is the workspace
  credential, `DATABRICKS_CLIENT_SECRET` or `DATABRICKS_CLIENT_SECRET_FILE`."
- **3.6, the table:** the three key rows point to the binding.
- **3.3:** "read through the bound source".
- **3.9:** the three environment names are refused.
- **Section 6:** the reader test covers the workspace credential only, plus the three keys from the
  directory.
- **Section 8:** slice 1 narrows to the workspace credential; slice 3 gains the `directory:`
  binding and depends on SD-043 slice 3.
- **Section 9:** names SD-043.

**Guides.**
- `jobs.md`: drop the `os.environ` advice and the authors `--setting`; add the bindings and
  `model_limits`.
- `hosting.md`:
  - drop `serving_alias` from the agent example, and drop "your `bindings` function must set
    `BATTEN_HOST_MATERIAL`";
  - say which context window a release assumes;
  - add the scope `READ` grant for the App's principal;
  - use the launcher's start line.
- Also `secrets-and-egress.md`, `deployment-schemas.md`, `ai-model.md`, `permission-requests.md`
  and `api-reference.md`.

**`scripts/public-api.json`.**
- `serving_alias` is removed.
- The `DatabricksBindings` fields named in decision 2 are removed, and `model_limits` is added.
- `AgentBindingConfig.model_limits` is removed, and its `context` changes type.
- The `EmbeddedHost` constructor leaves the public interface; `EmbeddedHost.from_environment`
  stays.

## 11. Slices, order and size

Sizes are rough, including tests.

1. **Authors and policy.** First: it puts the authors in an approved document and makes them
   required, where today the stop is off whenever neither the bindings nor the variable name them
   (section 2.4).
   It is independent of the other slices and of PR 317. It is not independent of draft 315: this
   slice makes private the constructor that 315 changes (315 adds `platform=` to it, and its
   `from_environment` requires the launcher). Whichever of the two lands second rebases onto the
   other.
   - `authors` in the environment document, required; `--authors` or the explicit `--no-authors`,
     printed at preparation.
   - `BATTEN_MANIFEST_AUTHORS` leaves `NAMES` and is refused at start in the App and the job.
   - `authors` and `policy` removed from `DatabricksBindings`, with main's fall-back to the
     variable and its refusal of two different lists (`_capabilities.py:effective_bindings`).
   - The variable also leaves `scripts/boundary_checks.py` and `scripts/workspace_host_build.py`.
     The runtime reads are exactly the three entries: the embedded App, the job and the standalone
     App.
   - It also leaves the no-self-approval rule in `permission-requests.md` and the references
     in `examples/time-tracker/databricks/README.md` and `permissions.json`.
   - The `EmbeddedHost` constructor becomes private, because its `authors` argument is a route
     around this slice.
   - This slice creates `novirhiza-batten-testing` (decision 2):
     - its packaging under `packages/`, its build in every release, attached to the GitHub release and not in the publish
       matrix (eight legs), and its place in the version check, the boundary model and `public-api.json`;
     - the test host entries, which take the bundle, the deployment folder and the digest and call
       `load`;
     - `prepare`, `provision`, `approve` and `bindings`, and the parts of `FakeWorkspace` that
       exist before slices 2 to 4: the principal check and the person's own read.

     Until slice 3, the test host entries and `approve` read batten's keys from the test's
     environment, as the host does today; they take no key arguments. Slices 2 to 4 add the
     serving, bound-scope and jobs parts of the fake, and slice 3 moves the keys into the fake's
     scope.
   - Preparation's core moves into `batten.hosting.databricks._preparation`, with the script as a
     thin command over it (decision 2).
   - An application that calls the constructor directly today changes:
     - its App calls `from_environment` with its bindings;
     - its tests use the test host entries.

     Batten's own tests that construct the host move the same way: eight test files call
     `EmbeddedHost(`.

   About 1,600 lines, most of them moved rather than new:
   - authors and policy, with tests, about 300;
   - the private constructor and the test host entries, about 150;
   - the new distribution's packaging, release leg and checks, about 150;
   - preparation's core moved, about 450;
   - `prepare`, `provision`, `approve`, `bindings` and the first parts of the fake, about 250;
   - batten's own tests moved, about 300.

   It may land as two pull requests in order: first the moved preparation and the test support,
   then authors, policy and the private constructor. It replaces the variable that main honours
   today.

   *An application can then delete:* the authors line of its App configuration and its job
   parameters.
2. **Model binding.**
   - The `model` binding with the workspace host as resource, found by requirement.
   - The load refusals, the derived identity and the host comparison.
   - `DatabricksBindings.model_limits` as the one home of limits, and the agent windows with the
     profile and revision batten sets.
   - One builder for every entry point; the standalone host refuses `model`.
   - The serving part of `batten.testing.FakeWorkspace`, about 100 lines of the total.
   - `DatabricksBindings.model`, the public `serving_alias` and `AgentBindingConfig.model_limits`
     removed.
   - Preparation writes and prints the binding.

   About 700 lines, plus tests moved from code-built aliases.

   *An application can then delete:* its endpoint and budget values and environment names, its
   `serving_alias` construction, its workspace host lookups and its second copy of the limits.
3. **Secrets binding.** After PR 317 (merged as `d950cd27`) and slice 1.
   - The shared parser, the check of the declared purposes, and `databricks-scope:` for Apps and
     jobs.
   - The rule for keys below a directory in `FileSecretSource`, used and tested on the local host.
   - The host document may name `directory:` as decision 4 says. As long as the Databricks host
     has no container platform, it refuses a start that names `directory:`, with the reason that
     this platform reads secrets from a scope. The container host's own slice opens it (SD-038
     slice 3, "using the binding"). Do not build a branch that opens a directory on a platform
     that does not exist yet.
   - Batten's keys, and a stored connection address, named in the stores and app-data bindings and
     read through the source in the App and the job, with the environment names refused there.
   - Notify through the same source.
   - The collision refusals.
   - The bound-scope part of `batten.testing.FakeWorkspace`, about 100 lines of the total.
   - `DatabricksBindings.secrets` removed.

   Decision 4 of this record defines the `directory:` form. This slice builds the rule for its
   keys and uses it on the local host. The Databricks host accepts the form when the container
   platform of SD-038 exists; until then it refuses it by name.

   About 650 lines.

   *An application can then delete:* its secret scope value and reader, the `os.environ` loop, and
   the App's secret resources for batten's keys and the stored address (after the `READ` grant).
4. **Jobs client.**
   - Today `workspace_user` constructs a client solely for `current_user.me()` and returns
     only the username; the job does not retain that client for later calls.
   - Batten builds the jobs API and a task factory that refuses definitions.
   - `jobs_api` and `jobs_task` removed.
   - The jobs part of `batten.testing.FakeWorkspace`.

   About 200 lines.

   *An application can then delete:* its jobs client and task factory. After slices 2 to 4 it has
   no settings file left.
5. **`people` codes.**
   - Pending, revoked, expired and unavailable reported apart; `not_known` stays an answer.
   - CONTRACT-021 and the jobs guide.

   About 100 lines. Independent; it can go at any time.

After slice 3: the workspace run of section 9.

## 12. The decisions the owner accepted

The owner accepted these with the rest of the record on 2026-12-25:

1. **Authors come from the environment document, and that slice goes first,** because the stop on
   an author approving their own release is off today whenever neither the bindings nor the
   variable name authors (decision 10, section 2.4).
2. **One reader for batten's keys in the App and the job:** the bound source, with the environment
   names refused there, and SD-038 and draft 315 amended to match. The operator's tools keep their
   reads until they are tied to the deployment (decision 5).
3. **The workspace host is pinned in the model binding and compared at start** (decision 12).
4. **Execution limits stay in the application's code,** in one home, rather than being declared in
   the release (decision 7). Until limits have a declared home, the stock standalone host refuses
   any release that declares `model`.
5. **A refused roster question fails the run,** and `not_known` is an answer (decision 8).
6. **An embedded application's page files are left for a record of their own** (section 7).
7. **The author list is required; an empty one must be explicit** and is printed as "control off".
   This bears on whether a deployment needs a second person (decision 10).
8. **A new test-support distribution,** `novirhiza-batten-testing` (module `batten.testing`), in
   neither lock, published with each release; its trusted publisher needs registering once. Its
   surface is the list in decision 2: it prepares, provisions and approves with batten's own code,
   offers no in-memory store family, and its host entries need PostgreSQL (decision 2).
9. **One public way into the embedded host:** `from_environment`; the constructor becomes private
   (decision 2).
10. **Preparation's core moves into an installed private module,** so that the script and the test
    support share one writer of documents. The script keeps its name and output, so ADR-024's text
    stays true, and preparation is not added to ADR-025's lists of commands. Whether preparation
    should become an installed command of its own, which would add to those lists, is the owner's
    decision; this record does not make it (decision 2).
11. **An application may move its pin at each slice or once at the end,** and the author line
    leaves its App in the same change as the move that includes slice 1 (section 6).
