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

**Status**: Proposed. Nothing is built. This record changes no code and no other record.

The decisions in section 4 were taken by the coordinator of this work from the owner's stated
rules: one code path, execution belongs to the host, and an application conforms to the host and
adds nothing beside it. They are not the owner's own answers. Each decision lists what was not
chosen and why, so that the owner can overrule any one of them.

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

One application on batten keeps a file of its own, `quoin-settings.json`, next to the documents
in the deployment folder. It holds four values for its jobs: a model endpoint, a token ceiling,
an owner-check switch and a secret scope. Its App takes the endpoint and the ceiling from two
environment names of its own. Batten never reads that file, and the digest does not cover it or
the environment names.

The question: what is the smallest change in batten after which an application needs no file or
environment name of its own, and everything a job or the App reads to bind a model or a secret is
in the documents the operator approves?

## 2. What batten does today

The facts below were read in the code at `main` (`b67cfe60`). `databricks/` means
`packages/batten-local/src/batten/hosting/databricks/`.

### 2.1 The job command

`batten-databricks job`, or `embedded.job_main(bindings)` from the application's own entry point,
runs `_job_command.py:job_command` in this order:

1. `_job_settings.apply`. Each task parameter `--setting NAME=VALUE` goes into `os.environ`.
   - Only batten's fixed names are accepted (`NAMES`): the environment SHA-256, the PostgreSQL
     resource, the audit directory, the CA file, the authors, the OTLP endpoint and protocol,
     the client id, `ENDPOINT_NAME` (the Lakebase endpoint) and `PG*`.
   - A name that holds a secret is refused, because anyone who can see a job can read its
     parameters.
2. `_environment.admit`. It loads the documents against `BATTEN_ENVIRONMENT_SHA256` and compares
   `BATTEN_POSTGRES_RESOURCE` with the document.
   - With a Lakebase pin, it also compares `PGHOST`, `PGDATABASE` and `ENDPOINT_NAME` with the
     approved pin, and refuses `PGPASSWORD` and `BATTEN_DATABASE_URL`
     (`lakebase/_endpoint.py:from_environment`).
   - It then checks the installed environment against the `databricks-apps` lock, the declared
     wheels and the declared install file (ADR-024).
3. The run request, the audit directory, and `check_entry`.
4. `_job_principal.check_principal`. The workspace must say that the process is the service
   principal in the host document's jobs binding (`runAs`).
5. `bindings()`. This is the application's factory, called with no arguments. It must set
   `jobs_api` and `jobs_task`.
6. The ledger key, the manifest authors, the host material and the identity key are read from
   the environment **after** the factory returns. That is why the jobs guide tells the factory to
   put them into `os.environ` itself.
7. `execute_job`. It builds the bindings through the same functions the App uses
   (`effective_bindings`, `with_ledger`, `with_realtime`, `with_settings`, `compose_capabilities`).

The App does not take a factory. `EmbeddedHost.from_environment(bundle, deployment, bindings=...)`
takes a built `DatabricksBindings`.

### 2.2 The model

- The release declares aliases only: `{id, purpose?, max_output_tokens?, structured?}`
  (`model/_values.py:parse_aliases`). `max_output_tokens` is optional; without it the cap is 1,024
  (`DEFAULT_OUTPUT_TOKENS`). No host value caps it.
- The endpoint, the provider, the `Budget` and the identity mode live in `AliasBinding`, inside
  `DatabricksBindings.model`. Application code builds it with
  `serving_alias(endpoint, budget, limits, workspace=..., identity=...)` (`_model_serving.py`).
  - `limits` is Tether's `ModelExecutionLimits`: response bytes, tool-argument bytes, attempts,
    request timeout and retry delay. It is required.
  - `workspace` is the bare workspace host name, which the application must find itself.
- The deployment adds one thing. When the stores binding lists `model`, `model_binding` replaces
  the spend counter with `PostgresSpend`, so every instance and every job share one count.
- An agent needs its alias bound with identity `caller` (`_agents.py`). `complete` refuses a
  `caller` alias (`model/_client.py`). Both refusals fail closed.
- An agent's context window is set in the application's `AgentOperator`, keyed by alias, with a
  `profile_id`. Tether compares that id with the one on a stored summary and refuses a summary
  made under another profile (`context_incompatible`). One application uses the endpoint name as
  this id.
- The ledger request for a model is `model/alias/<id>`, and for a secret `secrets/use/<purpose>`
  (`capabilities/_permissions.py`). **No request key carries the endpoint or the scope.**

### 2.3 Secrets

- The release declares secret purposes (CONTRACT-028). On Databricks the binding, purpose to key
  plus the source, is `DatabricksBindings.secrets`, built in code. Batten ships the source
  (`secrets/databricks.py:DatabricksScopeSource`), but no document names a scope.
- The stores binding's `notify` settings in the host document already name the secret **keys** of
  the notification channels. They are read through the code-built `bindings.secrets.source`
  (`_capabilities.py:notifications`, `_notify.py`). So the key names are approved, but the scope
  they are read from is not.
- Batten's own three secrets come only from the environment:
  - `BATTEN_LEDGER_KEY`, when the stores list `permissions`;
  - `BATTEN_HOST_MATERIAL`, when the deployment serves UMF tables;
  - `BATTEN_IDENTITY_KEY`, for a shared installation.

  The App gets them from App secret resources. Serverless job compute has no environment
  variables, so in a job the application's factory reads them from a scope and writes them into
  `os.environ`.
- The local host already binds secrets from a typed operator profile
  (`hosting/local/_profile.py:_secrets`): `{purposes: {purpose: key}, directory | databricks_scope}`.
  - It does not check that the bound purposes are the declared ones.
  - The bundled local host passes no workspace client, so `databricks_scope` is refused there.

### 2.4 Authors and policy

- `DatabricksBindings.authors` and `.policy` come from the factory. Without a factory, authors
  come from `BATTEN_MANIFEST_AUTHORS`, a task parameter. Neither is in an approved document.
- Authors stop self-approval: the ledger refuses an approver who is an author or the requester
  (`permissions/_ledger.py:_authorize`).
- The first submit of a revision fixes its authors for good. Request ids leave authors out, and
  only new ids are recorded. A wrong or empty list on the first start of a revision removes that
  stop for the revision's life.
- The policy sets automatic decisions, grant lifetimes and `max_open` at submit. Only
  `LOCAL_POLICY` is refused on a deployed host. Approvals made through the operator command use
  batten's `Policy()`.
- The approval command takes the approver as typed text (`--as`). Whether that should be an
  authenticated identity is an open question before the owner, separate from this record.

### 2.5 `people`

- A job asks whether a person is still admitted with `context.person(subject)`, declared as
  `people` (CONTRACT-021, rule 5). The ledger request is `people/read/roster`.
- An absent, pending, denied, revoked or expired grant, and an unreadable ledger, all reach the
  application as one code, `permission_denied`. `people` does not use the `_CODES` map
  (`permission_revoked`, `permission_expired`) that other capabilities use.
- The jobs guide says that a refused answer fails the run and is never read as "not admitted".

### 2.6 Files in the deployment folder

- `load` reads only named files:
  - the three documents;
  - in standalone mode, the renderer files;
  - for a non-table release, the worker and the install plan;
  - the declared install file, by path and hash.
- Nothing lists the folder. The start check walks `site-packages`, not the folder, and refuses
  any `sys.path` entry outside the standard library and `site-packages`. So a file in the folder
  can only ever be data, never imported code.
- ADR-024 decision 4 (accepted) makes the deployment the control: "deploy the prepared source
  unchanged". Its file-by-file comparison of the uploaded source with the prepared folder is the
  operator's deploy step, and it is not built.
- An embedded application's own page files are not pinned. Batten pins `app.js` and `app.css`
  only in standalone mode.

## 3. Who can change what

| Who | What they can change today without a new approval | After this record |
|---|---|---|
| Whoever can write the deployment folder | A file the application reads: endpoint, budget, scope, owner-check switch. An embedded application's page files | Changing a document changes the digest, and the host then refuses to start. Batten reads no unprepared file, and no application needs one for these values. Page files: unchanged (section 7) |
| Whoever can edit the job definition, or the App's `app.yaml` | The digest anchor itself, the `--setting` values (CA file, authors), the task template, and the application's own environment names (endpoint, budget) | The anchor, the CA file and the task template: unchanged. Authors leave the parameters. The application has no environment names left |
| The approver in the ledger | Whether the release may use an alias, a secret purpose, or the roster | Unchanged. The grant covers the **use** of an alias or purpose, not which endpoint or scope it is bound to |

**How far the claim goes.** The digest anchor is a task parameter and a line of `app.yaml`.
- "Covered by the operator's approval" therefore means covered as far as the job definition and
  the App's configuration are protected.
- Someone who can edit the job definition and also write a folder can point a job at a document
  set nobody approved.
- This record does not change that. It moves the values from places outside the chain into the
  chain, which helps wherever the writers of the folder and the editors of the job differ.
- The endpoint and scope are approved by whoever pins the digest, not by the ledger's approver.
  That is why preparation must show them (decision 11).

## 4. Decisions

### Decision 1. One path

On the Databricks host, the host document is the only source of the model binding and the
secrets binding.
- No form built in code beside it.
- No "document if present, otherwise code".
- No zero-argument factory kept for a release.

The break is taken once. Every deployment is prepared again, which gives a new digest and so a
new approval.

*Not chosen:*
- **An optional binding with the code path kept.** It keeps two paths forever.
- **One release of overlap.** Batten is pre-1.0, and an overlap is exactly where an application
  quietly falls back.

### Decision 2. Batten builds; the application receives nothing to look up

Batten builds the model binding, the secrets binding and the jobs client itself, the same way for
the App and for a job.
- `DatabricksBindings` loses `model`, `secrets`, `jobs_api`, `jobs_task`, `authors` and `policy`,
  so setting them is a type error, not a runtime refusal.
- `serving_alias` leaves the public interface.
- The factory, and the instance the App passes, keep only what is really code: hooks, `execution`,
  transports, the egress, ontology, governed, storage, graph and messaging providers, and
  `agents`.
- `job_main` and `EmbeddedHost.from_environment` keep their signatures.
- The jobs client is the workspace's jobs API as the process's own identity, which batten already
  builds for the principal check. Its task factory refuses to create definitions; creating them
  stays with `job-definitions`.
- Tests keep an internal seam to put a scripted backend behind an alias. It is not public.

*Not chosen:* **handing the factory a read-only view** of the application id, workspace host,
operations, built model and secrets, and a jobs client.
- The application needs none of these once batten builds the bindings.
- Handing back built bindings invites code to wrap or rebuild them.
- A raw jobs client is wider than anything else the application is given.

### Decision 3. One binding per requirement, found by requirement

The host document gains a binding for the requirement `model` and one for `secrets`, shaped like
the jobs bindings, with the consumer, the requirement id, a provider, a resource and `settings`.
The secret scope is the secrets binding's `resource`. The loader finds each binding by its
requirement, not by its position. `_declared_bindings` counts positions today and must change.

```json
{"requirement": "model", "provider": "batten.model.databricks-serving",
 "placement": "in-process", "ownership": "borrowed",
 "resource": "databricks:serving-endpoints",
 "settings": {"model": {"aliases": {
   "screening": {"endpoint": "example-endpoint", "tokens": 100000},
   "assistant": {"endpoint": "example-endpoint", "tokens": 400000, "windowSeconds": 86400}}}}}

{"requirement": "secrets", "provider": "batten.secrets.databricks-scope",
 "placement": "in-process", "ownership": "borrowed",
 "resource": "databricks-scope:example-scope",
 "settings": {"secrets": {"purposes": {"crm-api": "crm-token"}}}}
```

(Both also carry `consumer`, as every binding does.)

**One bend.** The secrets binding is required whenever anything in the deployment reads a secret:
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

### Decision 4. One shape across hosts

- **Secrets.** The binding's `settings.secrets` uses the local profile's shape and its parser:
  `purposes`, a map from purpose to key.
  - The parser moves out of `hosting/local/_profile.py` into one shared place.
  - The source comes from the binding's resource on Databricks, and from `directory` or
    `databricks_scope` in the local profile.
  - The parser gains the check it lacks, on both hosts: every declared purpose is bound, and
    nothing else.
- **Model.** The shape is defined once, `{aliases: {<alias>: {endpoint, tokens, windowSeconds?}}}`,
  so that the local profile can take the same section later. This record does not build the local
  side.

*Not chosen:* **a Databricks-only field set** (for example `scope` beside `databricks_scope`). It
means two parsers for one shape.

### Decision 5. Batten's own secrets come through the bound secret source only

On the App and on the job alike, batten reads the ledger key, the host material and the identity
key through the secrets binding's source, as the process's own identity, and keeps them in
memory.
- They never pass through the application's code and never through the environment.
- A process whose environment sets `BATTEN_LEDGER_KEY`, `BATTEN_HOST_MATERIAL` or
  `BATTEN_IDENTITY_KEY` is refused at start, so that the old route cannot linger unseen.
- The App's secret resources for these three go away.

**Each key's name lives in the binding that needs it,** because the key is required exactly when
that binding says so:
- The ledger key is named in the stores binding's settings, as `secretKeys: {ledger: "<key>"}`. It
  is required when the stores list `permissions`.
- The host material and the identity key are named in the app-data binding's settings, as
  `secretKeys: {hostMaterial: "<key>", identity: "<key>"}`. They are required when the binding
  serves tables or is shared.

`load` refuses a missing or extra key name. It also refuses an application purpose or a notify key
that names one of batten's keys. Otherwise an operator could hand the ledger key to the
application through `secrets`.

*Not chosen:*
- **All three under a `host` section of the secrets binding.** It works, but it mixes batten's keys
  into the application's binding, and the refusals then depend on a section rather than on the
  binding that needs the key.
- **The environment or a `NAME_FILE` reader** (draft PR 315). Serverless jobs have no environment,
  so only the scope works for both processes. A second reader is a second path.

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

### Decision 7. Execution limits are the author's, declared beside `max_output_tokens`

Each alias in the release may carry `limits`:

```json
{"id": "screening", "max_output_tokens": 4096,
 "limits": {"timeout_seconds": 120, "response_bytes": 131072,
            "tool_argument_bytes": 65536, "attempts": 1}}
```

- Every field is optional and has batten's default. Batten fixes the retry delay.
- This matches how `max_output_tokens` is handled today: declared per alias in the release,
  optional with a default, and not capped by a host value.
- The host document has no model limits today. This record adds none, so nothing caps these
  values except the declaration itself, which is approved with the release.
- An agent's context `profile_id` is set by batten to the alias's bound endpoint. The application
  writes the window sizes but no endpoint. Changing the endpoint then starts fresh summaries,
  because Tether refuses a summary made under another profile.

*Not chosen:*
- **The factory passes limits per alias.** That keeps model configuration in code beside the
  binding.
- **The operator sets them in the host document.** They describe what the author's code needs
  (a research draft's tool arguments), not a cost.

**A reason against declaring them:** they are Tether's adapter fields, so the release schema then
follows Tether's. The record keeps the four that describe the call and leaves the retry delay to
batten.

### Decision 8. A refused `people` call fails the run

As the jobs guide says, a job's `people` call that is refused is an error. The run fails, and the
answer is never read as "not admitted" or as "not checked". Never run without the check.
- `people` should report a revoked, expired or pending grant apart from an unreadable ledger, as
  other capabilities do (`permission_revoked`, `permission_expired`, and `permission_pending`,
  which is new), and `unavailable` for a ledger it cannot read. Then the failure tells the
  operator what to do: approve, re-approve, or look at the ledger.
- An operator who does not want the lookup stops the schedule, or ships a release that does not
  declare `people`.

*Not chosen:* **skip the run with a distinct recorded code** (one application's reader prefers
this).
- It keeps the guarantee that nothing runs unchecked.
- But a lapsed grant or an unreadable ledger then shows as a quiet run of skips behind successful
  runs. A visible failure is better.

### Decision 9. Notify keys come through the bound source

Whenever a secrets binding is present, the notify keys of the stores binding are read through its
source, also when the release declares no purposes.

### Decision 10. Authors and the ledger policy come under the approval

This is a slice of its own (slice 4).
- **Authors.** They come from the environment document, as a list of principals, written by
  preparation from `--authors`. `BATTEN_MANIFEST_AUTHORS` leaves the task parameters.
- **Policy.** It is batten's default `Policy()` on a deployed host. The factory field goes.

**What this control can stop:**
- An author approving their own release by mistake.
- An author approving it on purpose, when the author does not write the documents and cannot edit
  the job or App definition.
- A first start that fixes an empty author list because a parameter was forgotten.

**What it cannot stop:**
- An operator who is also an author and prepares the documents. They can leave themselves out.
- Anyone who can type another person's name at the approval command. The approver is typed text
  today (section 2.4). Until the approver's identity is authenticated, authors keep honest people
  apart; they do not stop a hostile one.
- A change of authors after a revision's first submit. The first submit fixes them. A new list
  needs a new release revision.

*Not chosen:* **authors in the release.** The author would write the list meant to stop the
author.

### Decision 11. Preparation shows what is pinned

- Preparation prints each binding with the endpoint and budget per alias, the scope, and the key
  names, next to the digest. The person who pins the digest then sees what they pin.
- A budget must be a positive integer, and `windowSeconds`, when given, a positive number.
- No ceiling in the host's limits. The budget is already the operator's own ceiling, in the same
  document and written by the same person, so a second number adds nothing.

## 5. What each process does after the change

**At load (prepare, App start, job start):**
- Find the `model` and `secrets` bindings by requirement.
- Model:
  - every declared alias is bound, and nothing else;
  - the endpoint matches the serving-endpoint name pattern;
  - the budget is positive.
- Secrets:
  - every declared purpose is bound, and nothing else;
  - the scope and keys match the scope source's patterns.
- Batten's own keys are named where needed, and no purpose or notify key names one of them.
- Unknown fields are refused.

**At start:**
- Batten reads its own secrets through the bound source.
- It builds `ModelBindingConfig`, with the workspace host taken from the workspace configuration
  the principal check already uses, the derived identity, the declared limits, and `PostgresSpend`
  when listed.
- It builds the `SecretsBinding`, the notify binding over the same source, and the jobs client.

The App and the job call one function for this.

**The application's code** returns hooks, `execution`, transports, providers and `agents`. It reads
no environment name, no file and no scope.

## 6. What an application changes

### Quoin

Two steps, with no release that reads both the old and the new form.

1. **Now, without batten.**
   - The owner check always asks. Quoin already declares `people`, so the file's switch could
     never widen anything without the ledger grant: today, switched off means every run is
     skipped.
   - Remove `owner_check` from the file, the `asks` chain (`Hooks`, `CollectHooks`, `Admission`,
     `owner_check=True` on the local host) and the runbook.
   - Under decision 8, a refused answer fails the run. It is not caught as "owner not active".
2. **After batten's slices 1 to 3.** One pull request moves the batten pin and changes the App and
   the job together. It deletes:
   - `quoin-settings.json`, `_settings`, `_need`, `SETTINGS`, `DEFAULT_SCOPE`, `WorkspaceSecrets`,
     the loop that writes batten's secrets into `os.environ`, the workspace host lookups (job and
     App), and the bundle reads in both entry points;
   - `QUOIN_MODEL_ENDPOINT`, `QUOIN_MODEL_TOKENS`, the `alias(...)`/`serving_alias` construction,
     and the per-release choice of aliases;
   - `Scheduled.secrets`, `Scheduled.api`, `_no_definitions`;
   - the `valueFrom` lines for batten's secrets in `app.yaml`.

   Quoin's model execution limits move into its release's alias declarations (decision 7). Its
   agent binding keeps the window sizes and drops the endpoint as the profile id.

   The runbook gains the prepare-time binding files and loses the settings file. The job and the
   App then build the same bindings, apart from the App's `agents` and the job's public-web
   transport.

### An application that builds its bindings in code

The batten examples and tests show the shape: `serving_alias` in the factory, a `SecretsBinding`
over a scope, `jobs_api` and `jobs_task`, and `os.environ` writes for batten's secrets. Such an
application:
- removes those fields from its `DatabricksBindings`;
- moves its model execution limits into its release;
- gives preparation a model binding and a secrets binding file;
- drops its environment names and App secret resources for batten's keys;
- prepares again and is approved again.

Its hooks, `execution`, transports and agents do not change.

## 7. Files preparation did not write

- ADR-024 decision 4 stays the control. A job reads its deployment folder at every run.
- After this record, no batten code and no conforming application reads a file there that
  preparation did not write. So building the file-by-file comparison guards nothing new for these
  values.
- **Proposal:** it stays on the ROADMAP item for comparing deployed source with the prepared
  folder. That item names the job's folder as well as the App's source.
- An embedded application's own page files are not pinned today. A changed script runs in every
  signed-in person's browser with their session. This record does not cover them. The ROADMAP
  item should name them, or a later record can pin a declared page folder as standalone mode pins
  its renderer.

## 8. Other work in flight

These are requests to each owner. This record edits none of them.

| Pull request | Bearing | Request |
|---|---|---|
| 317 (ready): operator credential reads through the secrets resolver, recorded | The secrets slice builds on it (`provider_secrets`, recorded host reads, notify credentials read per send) | Land it first. Slice 2 starts from it |
| 315 (draft, SD-038 slice 1) | Adds `batten.lakebase.read_secret` (`NAME` or `NAME_FILE`) for the same three secrets, and touches `_deployment.py`, `_environment.py`, `embedded.py`, `_job.py`, `_job_principal.py`, `_model_serving.py`, the prepare script and `public-api.json` | Under decision 5, batten's secrets have one reader: the bound secret source. On a container platform that source can be a directory in the same binding shape (decision 4). Please drop `read_secret` for these three, or let it read through the bound source. The owner orders SD-038 and this record. Slice 1 here (model) can go either side of 315 with a rebase; slice 2 here must not land beside a second reader |
| 304 (draft, SD-038) | The design behind 315; same decision about the embedded host's inputs | The same request, in the record |
| 303 (draft, SD-040, one release on two hosts) | A second host for the same release needs the same model and secrets shapes | Please take the shapes of decisions 3 and 4 for the second host's document, rather than define new ones |
| 327 (ready, approve a release's expected requests) | Authors decide who may approve | No change needed, and no order. After slice 4 the authors it checks against come from an approved document |

**The shared role's database address** (`BATTEN_DATABASE_URL` for a shared person role, needed by
its App and its jobs) is out of scope. It hangs on an open question about stored passwords. When
that is answered, its key name goes beside the host material and the identity key in the app-data
binding's `secretKeys`, read through the same source.

## 9. What needs a workspace

Everything in sections 4 and 5 can be proven locally:
- parsing and every refusal;
- the digest changing with a binding;
- building the bindings from the documents with a fake scope reader and a scripted backend;
- the job command end to end with fakes for the principal and the scope;
- App start;
- a clean `os.environ`;
- parity of the two hosts' secrets parser.

A workspace is needed for:
- a scope read as the service principal from serverless job compute, and from the App, in place of
  App secret resources;
- a serving call from a job with the workspace host taken from the SDK configuration;
- the embedded job entry point itself.

A first run of the embedded job entry point on the dev workspace is under way as separate work.
Its facts are pending and are not assumed here.

## 10. Records that change

Each change is made in the pull request of its slice, with these sentences or close to them.
Nobody edits ADR-024 or ADR-025.

- **CONTRACT-004 (proposed).** Add: "On the Databricks host, the host document binds each declared
  `model` and `secrets` requirement in a binding of its own, found by requirement. The secret
  scope is the secrets binding's `resource`. The secrets binding is present whenever the deployment
  reads a secret, with empty `purposes` when the release declares none."
- **SD-002.** Replace "Bindings are operator code, not part of the approved descriptors" with:
  "The model aliases, the secret scope and its keys, the jobs client, the authors and the ledger
  policy are bound by the host from the approved documents (SD-043). Operator code supplies hooks,
  execution, transports and the egress, ontology, governed, storage, graph and messaging
  providers."
- **ADR-018 (proposed).** Replace the consequence on `job_main` with: "An application's own entry
  point hands batten its hooks and providers only. Batten builds the model, secrets and jobs
  bindings from the approved documents and reads its own secrets through the bound secret source.
  A job's task parameters carry no authors."
- **CONTRACT-024, Databricks note.** "The host document binds each alias to an endpoint and a token
  budget (`tokens`, `windowSeconds`). The host derives the identity mode: an alias used by an agent
  is `caller`, every other alias `application`. An alias may declare `limits` (`timeout_seconds`,
  `response_bytes`, `tool_argument_bytes`, `attempts`) beside `max_output_tokens`." The schema
  `ai-model.schema.json` gains the optional `limits`.
- **CONTRACT-028, Databricks note.** "The secrets binding uses the local profile's `purposes` shape.
  Admission refuses an unbound declared purpose, a bound undeclared one, and a key that the host
  itself uses."
- **CONTRACT-021.** Add to rule 5: "A refused ask fails the run. `people` reports
  `permission_pending`, `permission_revoked` and `permission_expired` apart from `unavailable`."
- **Guides.**
  - `jobs.md`: drop the `os.environ` advice and `--setting` authors; add the bindings.
  - `hosting.md`: drop `serving_alias` from the agent example and "your `bindings` function must
    set `BATTEN_HOST_MATERIAL`".
  - Also `secrets-and-egress.md`, `deployment-schemas.md`, `ai-model.md`, `permission-requests.md`
    and `api-reference.md`.
- **`scripts/public-api.json`.** `serving_alias` is removed. The `DatabricksBindings` fields named
  in decision 2 are removed.

## 11. Slices, order and size

Sizes are rough, including tests.

1. **Model binding.**
   - The `model` binding in the host document, found by requirement.
   - `load` refusals and the derived identity.
   - `limits` on the release's aliases.
   - One builder for the App and the job, and the agent profile id from the endpoint.
   - `DatabricksBindings.model` and the public `serving_alias` removed.
   - Preparation writes and prints the binding.

   About 500 lines, plus tests moved from code-built aliases.

   *Quoin can then delete:* the endpoint and token values, its two environment names, the
   `serving_alias` construction and the workspace host lookup in the App.
2. **Secrets binding.** After PR 317, and after the owner has ordered SD-038 and this record.
   - The `secrets` binding with the scope as resource.
   - The shared parser and the declared-purpose check on both hosts.
   - Batten's three keys named in the stores and app-data bindings and read through the source,
     with the environment names refused.
   - Notify through the same source.
   - The collision refusals.
   - `DatabricksBindings.secrets` removed.

   About 500 lines.

   *Quoin can then delete:* `secret_scope`, `WorkspaceSecrets`, the `os.environ` loop and the App's
   secret resources for batten's keys.
3. **Jobs client.**
   - Batten builds the jobs API and a task factory that refuses definitions.
   - `jobs_api` and `jobs_task` removed.

   About 150 lines.

   *Quoin can then delete:* `Scheduled.api`, `_no_definitions` and its workspace client.
   `quoin-settings.json` is gone after slices 1 to 3.
4. **Authors and policy.**
   - `authors` in the environment document, from `--authors`.
   - `BATTEN_MANIFEST_AUTHORS` leaves `NAMES`.
   - `authors` and `policy` removed from `DatabricksBindings`.

   About 200 lines.
5. **`people` codes.**
   - Pending, revoked, expired and unavailable reported apart.
   - CONTRACT-021 and the jobs guide.

   About 100 lines. Independent; it can go first.

After slice 2, the workspace run of section 9.

## 12. Questions for the owner

1. **Should batten's own three secrets have one reader, the bound secret source of this record,
   replacing SD-038's environment and file reader in draft PR 315?** Recommendation: yes.
   Serverless jobs have no environment, so the bound source is the only form that works for the
   App and the job, and on a container host it can be a directory in the same shape.
2. **Should an embedded application's own page files be pinned by preparation, as the standalone
   renderer is, as part of this work?** Recommendation: no, not here. Name them in the ROADMAP item
   for comparing the deployed source with the prepared folder, and pin a declared page folder in a
   record of its own.
