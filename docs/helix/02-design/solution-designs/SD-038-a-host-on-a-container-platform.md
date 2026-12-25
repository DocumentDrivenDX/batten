---
ddx:
  id: SD-038
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-023
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-028
      kind: informed_by
    - id: SD-022
      kind: informed_by
    - id: SD-034
      kind: informed_by
    - id: SD-035
      kind: informed_by
---

# SD-038: The embedded host on a container platform, outside Databricks Apps

**Status**: Proposed. Nothing here is built. It depends on the sign-in verifier designed in SD-039 for
its acceptance, and on the record for one release on two hosts and one database (SD-040) for which
operations each host serves. ADR-025 (the operator profile) is assumed merged. Batten is read at
`24080727`.

## 1. The question

A consumer's first release needs a second Batten host, outside Databricks Apps, for people who are not
workspace users. It runs on a container platform, against the same Lakebase database, jobs and model
endpoint as the release's App. Asked:

- The ASGI host, gate, ledger, stores, readiness and drain run in the embedded shape: the application is
  the ASGI root, keeps its own routes and mounts `batten.api`.
- Lakebase is opened with the service principal's credential that Batten already mints
  (`generate_database_credential`), renewed before it lapses, and a connection open past the hour keeps
  working. TLS is `verify-full` with a CA bundle the operator can set.
- Jobs start on Databricks as today.
- No platform identity header is trusted. Identity comes only from the sign-in verifier.
- Secrets come from the operator: environment, or a mounted secret store.

Acceptance as asked: the stock release starts on a container platform with the PostgreSQL ledger and a
service principal's secret as operator input; it serves a declared operation to a person signed in
through the verifier, against Lakebase; drain and readiness behave as on the Databricks host.

Rules from the owner that shape the answer: one host implementation, single code paths, execution belongs
to the host, and every production host starts only from a hash-pinned lock on a named profile with
exactly one declared application wheel (ADR-024).

## 2. What exists today

Paths are in `packages/batten-local/src/batten/hosting/databricks/`.

- **The embedded host** (`embedded.py`). `EmbeddedHost.from_environment(bundle, deployment)` admits the
  deployment, opens the connection to Lakebase, and builds `DatabricksIdentities`, `Serving` and the
  routes. `gate(app)` wraps the application with `_Front` (liveness, 503 while closed or draining) and
  `RequestGate`. `serve(app)` runs uvicorn on `DATABRICKS_APP_PORT` with `proxy_headers=False` and a
  drain on shutdown.
- **Where Apps is woven in.** Only in a few places, but they are in the gate's path:
  - `_forwarded.py` and `identity.py` read `X-Forwarded-Email`, `X-Forwarded-User` and
    `X-Forwarded-Access-Token`; `_gate.py` compares `X-Forwarded-Host` with the origin's host name. Group
    admission (SD-022) and the invited door (SD-034) build on those values.
  - `_credentials.py` holds the person's forwarded token for "as the person" calls (governed data, files,
    the model).
  - `_environment.py` reads `BATTEN_IDENTITY_VERIFICATION` and `DATABRICKS_HOST` for `WorkspaceMe`.
  - `embedded.py` and `__main__.py` read `DATABRICKS_APP_PORT`.
  - `_deployment.py` checks the installed environment against one lock, `databricks-apps`.
- **The Lakebase credential is already renewed.** `batten.lakebase.LakebaseCredentials` mints through
  `WorkspaceClient().postgres.generate_database_credential`, keeps the token 45 minutes and mints again
  when a login is rejected (`HostedConnection._retry_after`). Connections are opened per call or held in
  the stores' pools, which ask for the password at each connect. `BATTEN_LAKEBASE_CA_FILE` already sets
  `sslrootcert`; without it the host passes `system`, which the wheel's libpq could not use on macOS (the
  consumer's public-path probe, 2026-12-23).
- **`LakebaseEndpoint.from_environment`** already refuses `PGUSER` other than `DATABRICKS_CLIENT_ID`, and
  `PGHOST`, `PGDATABASE` or `ENDPOINT_NAME` other than the deployment's pin.
- **Readiness** is `GET /api/readiness`, behind the gate, so it needs a signed-in person. Liveness is
  `/healthz` on the front.
- **The local host** resolves its fixture people from the `batten_local` cookie in each route
  (`hosting/local/__init__.py`, `_graphql_route.py`, `_invited.py`), not in one gate.

## 3. Design

### 3.1 One host, one platform part

There is one `EmbeddedHost`. What differs between Databricks Apps and a container platform is one value,
the **platform**, with two instances, `apps` and `container`. Each names:

| | `apps` | `container` |
| --- | --- | --- |
| Identity source (3.2) | The Apps headers, as today | The OIDC source of SD-039 |
| Host name check | `X-Forwarded-Host` equals the origin's host | `Host` equals the origin's host; no `X-Forwarded-*` header is read |
| A person's workspace token | Held from `X-Forwarded-Access-Token`, as today | None, ever |
| Lock profile (3.4) | `databricks-apps` | `databricks-container` |
| Port | `DATABRICKS_APP_PORT` | `BATTEN_PORT` |
| Default CA for Lakebase | `system`, as today | The locked `certifi` bundle |
| `identity` in readiness | `token` or `headers` | `oidc` |

Everything else is one code path on both: admission (roster, invitations), entitlements, the ledger,
audit, the stores, realtime, transfers, agents, jobs, the workspace client, the secret reader, readiness
and drain.

**How the platform is chosen.** The application's code does not change between hosts: the stock release
calls `EmbeddedHost.from_environment` on both. The operator prepares one deployment per host, and the
preparation writes `platform` into the host descriptor, which the environment digest pins. The host reads
the platform from the admitted deployment and checks the installed environment against that platform's
lock. `platform` is required: the preparation always writes it, and a deployment without it is refused, so
deployments are prepared again for the release that ships this. `container` is valid only with mode
`embedded`.

This is a document choosing a profile, which ADR-025 decision 4 rules out for the operator profile. It
is kept narrow: the document chooses only between the two serving profiles, which lock the same
distributions (3.4), so choosing either admits nothing the other refuses. The operator profile stays
chosen by its entry point alone. Question 2 asks the owner.

### 3.2 The identity source (the seam with SD-039)

Every host gate asks one question of one interface:

```python
class IdentitySource(Protocol):
    def identify(self, request: Request) -> SignedIn | str: ...
    async def still_signed_in(self, session: str) -> bool: ...
    def routes(self) -> Sequence[BaseRoute]: ...
    async def ready(self) -> bool: ...

@dataclass(frozen=True)
class SignedIn:
    issuer: str           # who vouched: the Apps platform, a registered issuer, the local host
    subject: str          # the issuer's stable subject, never an address
    session: str          # opaque; sign-out ends it
    expires: float | None
    email: str | None     # only an address the issuer verified; used only to match an invitation
    token: str | None     # a workspace token to hold for "as the person" calls; Apps only
```

- `identify` answers who signed in, or a short refusal reason that goes to the audit and is never shown.
  The Apps source keeps today's reasons (`absent`, `ambiguous`, `malformed`, `mismatch`); SD-039 adds its
  own.
- `still_signed_in` is asked where `still_admitted` is asked today: at a stream's heartbeat and at each
  agent turn's gate.
- `routes` are mounted by the host ahead of the gate, as `/_batten/join` is today. The OIDC source's
  sign-in, callback and sign-out routes are under `/_batten/sign-in/`.
- `ready` is folded into readiness (3.8).

Three sources sit behind it: the **Apps headers** (today's `ForwardedPeople`, the `WorkspaceMe` check and
the token header, moved and unchanged), the **local fixture people** (the `batten_local` cookie, moved
from the routes into the local host's single resolution), and the **OIDC source** (SD-039, which builds
only that one). Slice 1 moves the first two and changes no behaviour.

The host, not the source, turns `SignedIn` into an `Actor`. Admission is asked in today's order: the
roster, then (on Apps only) the admitting groups, then invitations. On the container platform a person
is admitted by a roster entry that names the issuer and subject, or by an invitation (SD-034 5.4: the
permanent id `invited:<32 hex>`, bound to the issuer and subject). SD-039 decides how issuer and subject
are written in the roster and in `Actor.subject`. The source never sees roles.

What the gate keeps on both platforms: the host name check, the `Origin` check on every method other than
`GET` and `HEAD`, the removal of `X-Forwarded-Access-Token` before the application sees the request, and
the refusal with one uniform 403.

### 3.3 What a host serves (the seam with SD-040)

- Each prepared deployment is for one host, and SD-040 puts that host's operation and role subset in it.
  The host asks the deployment whether an operation is served before it routes a call; how a call
  outside the subset is answered is SD-040's.
- Each host signs a person for the shared database role (SD-035) with its own key,
  `BATTEN_IDENTITY_KEY`, read by the secret reader (3.6). What the database accepts from which key, and
  for which issuers, is SD-040's.
- The container host never migrates. Tables and stores are migrated by the operator commands, in the
  operator profile, as today.
- The container host runs as its own service principal, so it is its own login in the database.
  Granting that login is part of the operator's runbook, which SD-040 extends for a second host.

### 3.4 The profile and its lock

A third host profile, `databricks-container`, in ADR-024's one check path (`_lock.differences`):

- **Resolution.** `scripts/host_locks.py` resolves `novirhyza-batten-local[lakebase,serving,sign-in]`,
  constrained to `uv.lock`, wheels only, every wheel by hash and every locked wheel's `RECORD` digest,
  for one target: Linux x86_64 with glibc 2.34 or later, CPython 3.11. The `sign-in` extra is SD-039's
  and names `cryptography`, which the Apps lock already holds at 51.0.1, so the distributions and versions
  are those of `databricks-apps`.
- **No tooling.** The lock has no `pip` and no `setuptools`, so an environment holding either is
  refused. The image's environment is built without an installer (3.5). This drops the seeded
  `setuptools` and its `distutils-precedence.pth`, which on Apps runs setuptools code at every start
  (ADR-023 decision 5), and the Apps image's changed `pip` `RECORD` digest.
- **Python 3.11.** No hard reason to differ from Apps was found: the lock, the wheels and the start check
  are already defined there, and a second Python would double the locks to keep in step.
- **x86_64 only.** A Linux arm64 target is on the ROADMAP for every profile; it is not added here.
- **The same declarations.** The deployment declares Batten's four wheels and at most one application
  wheel by hash, and the install file by hash (ADR-024 decisions 3 and 4). The preparation writes the
  install file with the same generator, from this profile's lock.
- **One more start check on this profile: the environment cannot be written by the host process.** At
  start the host refuses when it can write to the environment's `site-packages`, its scripts directory,
  or any directory or file a `RECORD` lists (`os.access`, one pass over the paths the check already
  walks). The image installs as root and runs as another user (3.5), so this holds; on Apps the App's
  user owns its environment, so the check is not made there.

The lock and its digest are approved by a decision record of their own, ADR-026, in the lock slice
(slice 2), with the CI job that installs the profile (section 6).

Spike, 2026-12-24 (thrown away): in `python:3.11-slim-bookworm` for linux/amd64 (CPython 3.11.18), a
venv made with `--without-pip`, installed by the base image's pip with
`pip --python /opt/app/bin/python install -r requirements.txt` from the `databricks-apps` install file and
Batten's four wheels, copied into a second stage and run as uid 65532 with `-P`, passed today's start
check (`check_installed`, with every wheel and the install file declared). `site-packages` was not
writable by that user. `sys.path` was the base interpreter's standard library and the venv's
`site-packages` only. The Apps install file holds `pip` and `setuptools`, so they were installed; the
container lock leaves them out.

### 3.5 The image, and what the operator must control

The preparation for `container` writes, beside the deployment, the install file and a `Containerfile`.
The `Containerfile` is generated, like the install file, and is the only supported build:

1. **Base image pinned by digest**, a CPython 3.11 image on Debian with glibc 2.34 or later, for
   linux/amd64. Build stage and run stage use the same digest.
2. **The build stage checks the install file before anything is installed.** It computes the install
   file's SHA-256 and compares it with the `install.sha256` the deployment declares; a difference stops
   the build. Then it makes a venv without pip and runs the base image's pip from outside it:
   `pip --python /opt/app/bin/python install --no-cache-dir -r requirements.txt`. The file is
   `--only-binary :all:` and `--require-hashes`, and every line is a wheel by hash.
3. **The run stage copies only the venv, the bundle and the deployment**, all owned by root and not
   writable by the run user. It sets a fixed non-root user, holds no secret and no build tool, and starts
   `python -P -m <application module>`. The operator runs it with a read-only root filesystem and one
   writable directory for `BATTEN_AUDIT_DIRECTORY`.

**What changes against Apps.** On Apps the platform ran `pip install -r requirements.txt` as the App's
user, with the App's client credentials in its environment, from whatever file the deployed source held.
A local sdist line ran its `setup.py`, which rewrote the declared file, and nothing inside the App could
see it (ADR-024 decision 4). In the image:

- the build runs in the application's CI from the prepared source, not on the platform, with no
  credentials in its environment;
- the install file is compared with the declared hash before pip runs, so no line the preparation did not
  write reaches pip, and every line is a hashed wheel: no code runs at install time;
- the environment cannot be written after the build by the process that runs, and the start check
  refuses one that can be.

So the start check's guarantee (ADR-024 "What is guaranteed") holds without the condition "if the App
was built from the declared install file", provided the operator controls these:

- **the build**: only the CI workflow on the release branch builds images, from the prepared source;
  the `Containerfile` and the workflow change only by reviewed pull request;
- **the registry**: only the CI identity can push; the host's runtime identity cannot;
- **the deployment**: the container platform runs the image by digest, never by tag, and the operator's
  deploy step records the digest it deployed with the release.

What it still does not see is the same as on Apps: code inside the application's own package, Batten's
own wheels trusted by their declared hash, and the interpreter's standard library, here from the pinned
base image.

### 3.6 Operator inputs

The secret reader is one function on both platforms: for a secret `NAME` it reads the variable `NAME`,
or the file at the path in `NAME_FILE` (a mounted secret); both set is refused. It is used for every
secret below, and for SD-039's client secret. The workspace client is built one way on both platforms:
OAuth machine-to-machine with `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID` and the secret
`DATABRICKS_CLIENT_SECRET`, with `auth_type` set, so no other credential the SDK might find is used.

| Input | On Apps | On a container platform |
| --- | --- | --- |
| `BATTEN_ENVIRONMENT_SHA256`, `BATTEN_POSTGRES_RESOURCE`, `BATTEN_APP_ORIGIN` | operator, in `app.yaml` | operator |
| `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID` | platform | operator |
| `DATABRICKS_CLIENT_SECRET` (secret) | platform | operator |
| `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `ENDPOINT_NAME` | platform, from the database resource | operator; checked against the pin and the client id, as today |
| `BATTEN_LAKEBASE_CA_FILE` | optional | optional; the locked `certifi` bundle when unset |
| `BATTEN_LEDGER_KEY`, `BATTEN_HOST_MATERIAL`, `BATTEN_IDENTITY_KEY` (secrets) | operator, when the deployment needs them | the same; `BATTEN_IDENTITY_KEY` is this host's own (3.3) |
| `BATTEN_AUDIT_DIRECTORY` | operator | operator: the one writable directory |
| `BATTEN_DATABASE_CONNECTIONS`, `BATTEN_MANIFEST_AUTHORS` | optional | optional |
| Port | `DATABRICKS_APP_PORT`, platform | `BATTEN_PORT`, operator |
| The issuer registration and its client secret | none | SD-039 |
| `BATTEN_IDENTITY_VERIFICATION`, `BATTEN_PERSON_TOKEN_SECONDS` | operator | refused (3.9) |

### 3.7 The Lakebase credential and TLS

The credential path does not change. The service principal mints a database credential for the
endpoint; the host keeps it 45 minutes, mints again before it lapses and when a login is rejected, and
every new connection, in a pool or per call, asks for the current one. There is no timer: a token is
minted when a connection needs one.

**Open connections.** Lakebase is expected to check the token only at login (section 7 proves it). A connection opened before the token lapses
stays open; one that the server or the network closes, for example when compute is suspended, is opened
again with a fresh token. What is held open for long: the stores' pools (which open new connections
through the password callback), and the realtime relay's `LISTEN` connection. Slice 3 makes sure the
relay reconnects with the current credential and resubscribes, and the CI test (section 6) forces both
cases. That a connection open past the hour keeps working on Lakebase itself is proven only on the
workspace (section 7).

**TLS** is `verify-full` on both platforms. On the container platform the default root is the `certifi`
bundle from the lock, a file whose bytes the lock's `RECORD` digest pins, so the trust store changes only
with a lock change. The operator may name another file with `BATTEN_LAKEBASE_CA_FILE`. The host never
falls back to `sslmode=require` and never to `system` on this platform.

### 3.8 Readiness, liveness and drain

- **Liveness** stays `/healthz` on the front, unauthenticated, on both platforms.
- **Readiness for probes** is added on the front at `/readyz`, unauthenticated, on both platforms. It
  answers 200 or 503 with `{"ready": true|false}` and nothing else. A container platform probes without a
  session, and `/api/readiness`, behind the gate, would refuse it. Ready means: open, not draining, the
  audit ready, the host running, and the identity source ready.
- **`/api/readiness`** keeps its detail behind the gate, with `identity` naming the source.
- **Drain** is today's: on `SIGTERM` uvicorn stops accepting, the host marks itself draining (new
  requests get 503 and `/readyz` 503), ends streams and agent turns, waits up to 10 seconds for calls in
  flight, then closes the stores. The operator gives the container a termination grace period of at least
  20 seconds and routes only to ready replicas. Batten adds no delay before it stops accepting; whether a
  platform's ingress needs one is a question for the real platform run (section 7).
- **Several replicas** work as several App instances do: admission reads are per instance and at most 60
  seconds old, and realtime goes through the PostgreSQL relay.

### 3.9 What is refused

At start, on the container platform:

- a deployment prepared for `apps`, or for mode `standalone`;
- an installed environment that differs from the `databricks-container` lock, as for every profile; and
  one the host process can write (3.4);
- admission by workspace group (`groupRoles`, `admitting`) and group names (SD-022), which need a
  person's workspace token;
- a release that uses a capability as the person: governed data, files or the model under a person's
  token. The service principal's own bindings are unaffected;
- `BATTEN_IDENTITY_VERIFICATION` and `BATTEN_PERSON_TOKEN_SECONDS`, which only mean something with
  platform headers;
- `DATABRICKS_TOKEN` or any other workspace credential than the client id and secret;
- no issuer registered (SD-039).

On a request, on the container platform: no `X-Forwarded-*` header is read for identity or host name; a
request with forged Apps headers and no session is refused like any request with no session, and one with
a session is that session's person, whatever the headers say. `X-Forwarded-Access-Token` is removed
before the application sees the request, as on Apps.

### 3.10 Jobs

Unchanged. The host starts the release's jobs through the workspace client as its service principal,
which needs the right to run those jobs. A job runs as the job's own identity, as today. Question 3 asks
the owner whether the host that faces outside people may start jobs at all.

## 4. What does not change, and what is not covered

- The Apps host's behaviour, its lock and its guarantee. Slice 1 is a refactor with no change.
- The operator profile and its commands (ADR-025).
- Not covered: arm64 images; a platform's own identity (for example a cloud's managed identity
  federated to the service principal, question 1); serving a model as the service principal for people
  with no token (a separate request); private networking to Lakebase, which the public path makes
  optional; a pre-stop delay; anonymous routes, which this host does not serve.

## 5. Alternatives considered

- **A second host class for containers.** Rejected: two gates, two `Serving` set-ups and two route
  tables to keep in step, against single code paths.
- **Choosing the platform by an entry point instead of the document.** The stock release would need a
  second entry module or a variable, and one release on two hosts (SD-040) wants the same wheel and the
  same `main` on both. An entry point chosen by a variable is the document choice, unpinned.
- **Reusing the `databricks-apps` lock in the image.** It admits `pip` and `setuptools`, and its `pip`
  digest is the Apps image's. A container lock without tooling is stricter at no cost.
- **Trusting a reverse proxy's identity headers when the operator selects them.** Rejected: the request
  is that no platform header is trusted, and an option to trust them is a second identity path to test
  and to get wrong. A proxy in front (TLS, rate rules) passes `Host` and nothing else matters.
- **Taking the CA from the operating system.** The macOS wheel's libpq found no system roots, and on
  Linux where the wheel's OpenSSL looks is not something the image pins; a bundle from the lock is pinned
  and the same everywhere.

## 6. Tests and acceptance

**Unit and integration, in `check`:**

- The three identity sources behind the interface, with today's tests unchanged (slice 1).
- The container platform with a fixture identity source: forged `X-Forwarded-Email`, `X-Forwarded-User`,
  `X-Forwarded-Host` and `X-Forwarded-Access-Token` with no session are refused with the reason the source
  gives; with person A's session and B's headers the call is A's; the token header never reaches the
  application and the vault holds nothing; a wrong `Host` is refused.
- Each refusal in 3.9.
- The secret reader: variable, file, both, neither.
- `/readyz` before open, open, draining, and with the source not ready.

**The profile job, in `check`** (`scripts/container_profile.py`, Linux x86_64, Python 3.11): builds the
image from a prepared example, runs the start check in it, and is refused with `pip` added to the venv,
with a writable `site-packages`, with an install file other than the declared one, and under the
`databricks-apps` platform. The build is refused when the install file's hash differs from the
declaration.

**The acceptance test in a container, in CI** (`scripts/container_host.py`, on the GitHub runner with
Docker), starting the stock example release unchanged:

- three containers on one network: PostgreSQL 18 with TLS from a test CA made by the test; a stand-in
  for the workspace that answers the OAuth token endpoint for a fabricated client id and secret and
  `generate_database_credential`, by setting a new password on the service principal's login and returning
  it; and SD-039's test issuer;
- the image built by the generated `Containerfile`, run read-only and non-root, with only the inputs of
  3.6, secrets as mounted files, `BATTEN_LAKEBASE_CA_FILE` naming the test CA;
- checks: `/readyz` becomes ready; a person signed in through the test issuer and admitted by the roster
  runs a declared operation and its audit row names them; a request with forged Apps headers for that
  person and no session is refused, and one with another person's session acts as that person; the test
  changes the login's password behind the host's back, and the next call succeeds after one rejected login
  and one new mint; an open realtime stream survives a `pg_terminate_backend` of its relay and the next
  event arrives; `SIGTERM` during a stream turns `/readyz` to 503, ends the stream and exits within the
  grace period; with the stand-in down at start, `/readyz` stays 503 and nothing is served.

The stand-in and the test issuer are test code under `tests/`, not a second implementation.

## 7. What only a workspace or a real container platform can prove

On the dev workspace (profile `ashlar-dev`), with a service principal made for the run and deleted after:

- the principal mints a credential and connects, and which grants that needed;
- a connection held open past the token's hour keeps working, and one closed by a compute suspend opens
  again with a new token;
- `verify-full` with the locked `certifi` bundle against Lakebase's certificate chain;
- a job started by the principal runs;
- the image runs `lakebase-probe` with the principal's secret from a mounted file.

None of this needs the sign-in verifier, so it runs before it lands.

On a real container platform, with the owner's approval for the account it runs in:

- the ingress passes `Host` unchanged and the gate's host check holds behind it and behind a proxy in
  front;
- the platform's readiness probe routes only to ready replicas, `SIGTERM` and the grace period behave as
  in CI, and whether a rollout drops requests without a pre-stop delay;
- secrets mounted as files, a read-only root filesystem and a non-root user are accepted by the platform;
- the image is pulled by digest; the first response after a cold start (credential mint and connect);
- egress to the workspace and Lakebase from the platform's network, with public DNS.

## 8. Slices

Working days for one engineer, including tests and review rounds.

| # | Slice | Needs | Days |
| --- | --- | --- | --- |
| 0 | This record | — | 1 |
| 1 | The identity source interface; the Apps headers and the local fixture people moved behind it; `platform` in the deployment, written by the preparation, `apps` only; the secret reader; the workspace client built one way; `/readyz`. No behaviour change. SD-039 builds on it | — | 5 |
| 2 | The `databricks-container` lock with no tooling, ADR-026 with its digest, the per-platform check in `check_installed`, the writable-environment check, `container_profile.py` in CI | 1, SD-039's `sign-in` extra named | 2.5 |
| 3 | The `container` platform: `Host` check, no person token, the refusals of 3.9, the `certifi` default, `BATTEN_PORT`, the relay reconnecting with the current credential | 1 | 3 |
| 4 | The preparation for `container`: the generated `Containerfile` and its hash check; the example built as an image in CI | 2, 3 | 2 |
| 5 | The workspace run of section 7, with the image and `lakebase-probe` | 4 | 1.5 |
| 6 | The acceptance test in containers (section 6) | 4, SD-039's verifier and test issuer | 3.5 |
| 7 | The run on a real container platform | 6, an account the owner approves | 1.5 |
| | **Total** | | **20** |

Slices 1 to 5 do not wait for SD-039. Slice 6 is where the two meet.

## 9. Shared files this changes

Each change lands only after the work in flight on these files is merged, and with the coordinator told
first.

- `packages/batten-local/src/batten/hosting/locks/`: new `databricks-container.json` and `.txt`; the
  existing locks unchanged.
- `scripts/host_locks.py`: the profile, its target and extras, and leaving tooling out for it.
- The approved digests: a new table in ADR-026; the ADR-024 and ADR-025 tables unchanged.
- `_deployment.py`: `LOCK` becomes the platform's profile.

## 10. Where this differs from the request

- **"Only the PostgreSQL ledger and a service principal's secret as operator input"** understates it.
  The container host takes what the Apps host takes, plus what Apps injects (3.6), plus the issuer
  registration. What it does not need is anything new beyond those.
- **"Refreshes it hourly"**: there is no hourly refresh. A token is minted when a connection needs one and
  the cached one is older than 45 minutes or was rejected.
- **"Keeps open connections"**: a connection closed by the server or the network cannot be kept; the
  guarantee is that it is opened again with a current token, and that one left open past the hour keeps
  working, which is Lakebase's behaviour to prove on the workspace.
- **The readiness probe** needs an unauthenticated readiness answer, which the request does not mention.
- **The sign-in request's "platform headers are never trusted unless the operator selects them"** and this
  request's "trusts no platform identity header" disagree. This design has no option to trust them.
- **The estimate.** 15 to 25 working days for this host and the sign-in verifier together was by analogy,
  before the host locks. This host alone is about 20 (section 8), of which the profile, the image and its
  CI are about 6.5 that the analogy did not have.

## 11. Questions for the owner

1. **May the container host hold a service principal's client secret, or must it use a federated
   identity with no stored secret?** Recommended: the secret, from a mounted file, rotated by the
   operator, for the first release. Federating a container platform's own identity to the service
   principal removes the stored secret, but it is specific to each platform and needs a workspace
   administrator to set a federation policy; it can follow as one more credential source.
2. **May the prepared deployment's `platform` choose between the two serving profiles?** ADR-025 rules
   that no document chooses a profile. Recommended: yes, for `databricks-apps` and `databricks-container`
   only, because they lock the same distributions and the stock release must run unchanged on both. The
   operator profile stays chosen by its entry point.
3. **May the host that outside people reach start jobs?** A compromised host could start any job its
   principal may run. Recommended: yes, limited to the jobs of the operations that host serves (SD-040),
   with the right to run those jobs and no other granted to its principal.
4. **Is deploying by digest from a registry only CI can push to enough, or must the deploy step verify a
   signed build attestation?** Recommended: by digest, recorded by the operator's deploy step, for the
   first release. A signed attestation checked before deploy adds about one day and one operator step,
   and protects against a registry credential that leaks.
