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
    - id: ADR-025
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

# SD-038: The container host: the embedded host on a container platform, outside Databricks Apps

**Status**: Accepted by the owner on 2026-12-25, with the service principal's client secret stored for
the first release and federation later (question 1). Nothing here is built. It relies on the sign-in
source designed in SD-039, and on the record for one release on two hosts and one database (SD-040), which
owns which operations each host serves, the signer rules, the removal rule and which secrets each host
holds. Batten's own keys are bound as SD-043 (accepted the same day) says.
Batten is read at `11628fa0`. In this record the **container host** is the embedded host started with
the platform value `container`; the **Apps host** is the same host with the platform value `apps`.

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
- No platform identity header is trusted. Identity comes only from the sign-in source.
- Secrets come from the operator: environment, or a mounted secret store.

Acceptance as asked: the stock release starts on a container platform with the PostgreSQL ledger and a
service principal's secret as operator input; it serves a declared operation to a person signed in
through the sign-in source, against Lakebase; drain and readiness behave as on the Apps host.

Rules from the owner that shape the answer: one host implementation, single code paths, execution belongs
to the host, and every production host starts only from a hash-pinned lock on a named profile with
exactly one declared application wheel (ADR-024), the profile chosen by the entry point, never by a
document (ADR-025 decision 4).

This is a host **attached to Databricks**: Lakebase, the workspace client, Databricks jobs, Volumes and
the model endpoint stay as they are. It is not the generic container host, with backends chosen per
platform, that the owner's study of other platforms describes. A generic host would reuse what this
record builds: the identity-source seam (3.2), the bound secret source on a directory (3.6), `/readyz`
(3.8), the image and its build (3.5), and the check that the host cannot write its environment (3.4).
What it would replace are the Databricks backends. A sign-in source that verifies a front proxy's signed
assertion (Access, IAP, a load balancer's OIDC header) would be one more source behind the same seam; it
is deferred, not ruled out. Unsigned proxy headers stay refused.

## 2. What exists today

Paths are in `packages/batten-local/src/batten/hosting/databricks/`.

- **The embedded host** (`embedded.py`). `EmbeddedHost.from_environment(bundle, deployment)` admits the
  deployment, opens the connection to Lakebase, and builds `DatabricksIdentities`, `Serving` and the
  routes. `gate(app)` wraps the application with `_Front` (liveness, 503 while closed or draining) and
  `RequestGate`. `serve(app)` runs uvicorn on `DATABRICKS_APP_PORT` with `proxy_headers=False` and a
  drain on shutdown.
- **Where Apps is woven in.** In a few places, all in the gate's path:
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
  when a login is rejected (`HostedConnection._retry_after`). Every pool asks for the current credential
  at each connect: the stores' pools through `hosted.async_password`, and the agent store, whose
  `agent_store(...)` receives the same callback (`_agent_store._where` passes `password`, and Tether's
  pool calls it for each new connection). `approval.py`, which takes a static connection string, is the
  Apps host's standalone mode and is not used by the container host (3.9).
- **Realtime polls a table.** `PostgresRealtimeRelay` writes to `realtime_events` and polls it every 0.5 s
  through its connection source, backing off on `StoreUnavailable`. It holds no `LISTEN` connection.
- Since pull request 318 the host checks Lakebase's certificate against the `certifi` bundle batten
  ships, unless the operator names their own file with `BATTEN_LAKEBASE_CA_FILE`; a certificate that does
  not verify stops the connection with `database_certificate_unverified`.
- **`LakebaseEndpoint.from_environment`** already refuses `PGUSER` other than `DATABRICKS_CLIENT_ID`, and
  `PGHOST`, `PGDATABASE` or `ENDPOINT_NAME` other than the deployment's pin.
- **Readiness** is `GET /api/readiness`, behind the gate, so it needs a signed-in person. Liveness is
  `/healthz` on the front.
- **The audit.** `LocalObservations` writes each audit frame to the stores' audit table first, when the
  deployment binds the `audit` store component (a call fails if that write fails), then to a file in
  `BATTEN_AUDIT_DIRECTORY`, with the trace spans and the refused-request events.
- **The local host** resolves its fixture people from the `batten_local` cookie in each route
  (`hosting/local/__init__.py`, `_graphql_route.py`, `_invited.py`), not in one gate.

## 3. Design

### 3.1 One host, one platform part, chosen by the entry point

There is one `EmbeddedHost`. What differs between the two platforms is one value, the **platform**, with
two instances, `apps` and `container`. Each names:

| | `apps` | `container` |
| --- | --- | --- |
| Identity source (3.2) | The Apps headers, as today | The sign-in source of SD-039 |
| Host name check | `X-Forwarded-Host` equals the origin's host | `Host` equals the origin's host; no `X-Forwarded-*` header is read |
| A person's workspace token | Read from `X-Forwarded-Access-Token` by the Apps platform part only | None, ever |
| Lock profile (3.4) | `databricks-apps` | `databricks-container` |
| Port | `DATABRICKS_APP_PORT` | `BATTEN_PORT` |
| `identity` in readiness detail | `token` or `headers` | `oidc` |

Everything else is one code path on both: admission, entitlements, the ledger, audit, the stores,
realtime, transfers, agents, jobs, the workspace client, the secrets binding, the database's CA, readiness
and drain.

**A Batten launcher names the platform, and there is no default.** The application's code does not
change between hosts. Every embedded host starts through one of two launchers, which differ only in the
platform they set:

```text
python -P -m batten.hosting.databricks.apps <application module or script>
python -P -m batten.hosting.databricks.container <application module or script>
```

The launcher sets the platform for the process, once, then runs the application's module or script as
`__main__` (`runpy`), so its own `main` runs unchanged. An application that keeps an entry module of its
own calls the launcher's `run(main)` instead. `EmbeddedHost.from_environment` reads the platform the
launcher set, and **refuses to start when no launcher set one**. The constructor, which tests use, takes the
platform as a required argument. Batten's own standalone App entry, `python -m batten.hosting.databricks`,
is already a Batten entry point and names `apps` itself. The generated `Containerfile` (3.5) makes the
container launcher the image's `CMD`, so the image's digest pins the choice.

**The deployment must agree.** The preparation writes `platform` into the host descriptor, pinned by the
environment digest. At start the host refuses a deployment whose `platform` differs from the entry
point's. `platform` is required, so every deployment is prepared again for the release that ships slice
1, and every environment digest changes (slice 1). `container` is valid only with mode `embedded`; mode
`standalone` is the existing Apps mode in which Batten renders its own pages, and is unrelated to this
host.

**What keeps a container host off the Apps header source.** Two layers:

1. **Launcher and agreement.** The identity source is part of the platform, and only a launcher fixes the
   platform. A deployment prepared for `container` is refused under the Apps launcher before any identity
   source is built, and an `apps` deployment is refused under the container launcher. A process started
   without a launcher, for example the App's own command copied into a container, refuses to start. The
   sign-in source never reads a platform header. A container on the Apps header source therefore needs
   someone to write the Apps launcher into the container's command and give it an `apps` deployment: a
   deliberate act, not an omission.
2. **What remains is the operator's.** The App's secrets and identity key exist only in the App's
   environment, and the image is built only by the generated `Containerfile` in CI (3.5).

Section 3.11 says why neither a lock rule nor a tripwire on the Apps runtime's variables is used instead.

### 3.2 The identity source (the seam with SD-039)

Every host gate asks one question of one interface. This record owns it; SD-039 and slice 1 use this
text:

```python
class IdentitySource(Protocol):
    sign_in: str | None
    """The path a browser with no session is sent to; None for the Apps and local sources."""

    async def identify(self, request: Request) -> SignedIn | str: ...
    async def still_signed_in(self, session: str) -> bool: ...
    def routes(self) -> Sequence[BaseRoute]: ...
    def ready(self) -> bool: ...


@dataclass(frozen=True)
class SignedIn:
    issuer: str             # who vouched: the Apps platform, a registered issuer, the local host
    subject: str            # the issuer's stable subject, never an address
    session: str            # opaque; sign-out ends it
    expires: datetime | None  # timezone-aware UTC; None when the source sets no end
    email: str | None       # only an address the issuer verified; used only to match an invitation
```

- `identify` is async because the sign-in source reads its session row. It answers who signed in, or a
  short refusal reason that goes to the audit and is never shown. The Apps source keeps today's reasons
  (`absent`, `ambiguous`, `malformed`, `mismatch`); SD-039 adds its own.
- `still_signed_in` is asked where `still_admitted` is asked today: at a stream's heartbeat and at each
  agent turn's gate.
- `routes` are mounted by the host ahead of the gate, as `/_batten/join` is today. The sign-in source's
  routes are under `/_batten/sign-in/`.
- `ready` is a cheap flag (3.8).
- **A person's workspace token is not in `SignedIn`**, so no host can carry one through the seam by
  mistake. The Apps platform part reads `X-Forwarded-Access-Token` itself, by a path the other platforms
  do not have, for the token vault and for `WorkspaceMe` and group admission. On the container and local
  platforms that path does not exist and the vault holds nothing.

Three sources sit behind it: the **Apps headers** (today's `ForwardedPeople` and `WorkspaceMe` check,
moved and unchanged), the **local fixture people** (the `batten_local` cookie, moved from the routes into
one resolution), and the **sign-in source** (SD-039, which builds only that one). Slice 1 moves the first
two and changes no request-level behaviour.

The host, not the source, turns `SignedIn` into an `Actor`, through admission. On the container host
everyone is admitted by invitation (SD-034, SD-039): the permanent id is minted at joining and bound to
the issuer and subject. **No roster people on the container host in the first release**: a roster entry in
a container deployment is refused at start. The source never sees roles.

What the gate keeps on both platforms: the host name check, the `Origin` check on every method other than
`GET` and `HEAD`, the removal of `X-Forwarded-Access-Token` before the application sees the request, and
the refusal with one uniform 403.

### 3.3 What a host serves (the seam with SD-040)

- Each prepared deployment is for one host. SD-040's loader cuts the release to that host's operation and
  role subset before the registry, gate and entitlements are built. The container host routes a call by
  the same lookup in that cut registry as the Apps host; there is no second check.
- Each host signs a person for the shared database role (SD-035) with its own key,
  `BATTEN_IDENTITY_KEY`, read through the bound source (3.6). What the database accepts from which signer,
  and the container host's permanent-id prefix, are SD-040's. The container host's signer never signs
  the batch identity (3.10).
- The container host never migrates. Tables and stores are migrated by the operator commands, in the
  operator profile (ADR-025).
- The container host runs as its own service principal, so it is its own login in the database. Its
  grants are SD-040's.
- **Database login: the principal's own role, made with the SQL function.** The container host logs in
  only with the credential minted for its service principal, as the role whose name is the principal's
  application id. It has no password login. How the role is made is the whole difference, because UMF
  refuses a host login with `REPLICATION` (`identity-login-invalid`):
  - **Made with the SQL function**, as the project's owner: `CREATE EXTENSION IF NOT EXISTS
    databricks_auth; SELECT databricks_create_role('<application id>', 'service_principal');`. The
    role has `LOGIN`, no `REPLICATION`, no other power and no memberships, and the owner holds `ADMIN` on
    it, an edge in the other direction that UMF's check does not follow. Once the operator grants it `SET`
    on the person role (SD-040's grants), UMF's login check accepts it.
  - **Never with the role API, and never by letting an App's database resource make the role**: both
    give it `REPLICATION`, which the owner cannot remove, and UMF refuses it. A resource attached to a
    role already made left `REPLICATION` off on 2026-12-25, but a deployment with one attached was not
    tried, so no resource is attached (SD-040 3.3).

  The dev workspace showed this on 2026-12-25 (probe, scratch project, PostgreSQL 18.7): the SQL-made role
  passed UMF's check before and after two sign-ins with two minted credentials over TLS, from inside a
  scratch App with no database resource, and the platform did not change the role at sign-in; roles made
  the other two ways had `REPLICATION`. The test principal was a scratch App's own; a standalone principal,
  restarts and longer periods are left to the workspace run (section 7).

  UMF runs its login check at installation, at migration verification and at inspection, not when a host
  starts; at start UMF's session only compares `session_user` with the configured login. So the
  operator's `stores-migrate` and `tables-migrate`, which name this login, refuse it through UMF's check,
  and a role changed after that is not caught by UMF until the next migration or inspection. That is why
  a start check is needed, and the container host's is SD-040 3.3's, built in SD-040's slice 4: batten's
  start check (`signing.observe_head`) reads the catalog facts without a lock, passes them to UMF's one
  login operation, and maps its answer to the four refusals of SD-040's one table for both hosts
  (`login-cannot-log-in`, `login-privileged`, `login-reaches-identity-tables`, `login-wrong-roles`). The
  container host adds no check of its own, and batten holds no SQL copy of the rule. On Lakebase, when
  the attribute is `REPLICATION`, the text of `login-privileged` gives the likely cause in plain words:
  "the database login <name> has REPLICATION; on Lakebase that happens when the role was made with the
  role API or by an App's database resource; drop it and make it with databricks_create_role". The
  container host serves no real users before SD-040's slice 4 has merged.

### 3.4 The profile and its lock

A third host profile, `databricks-container`, in ADR-024's one check path (`_lock.differences`):

- **Resolution.** `scripts/host_locks.py` resolves `novirhyza-batten-local[lakebase,serving,sign-in]`,
  constrained to `uv.lock`, wheels only, every wheel by hash and every locked wheel's `RECORD` digest,
  for one target: Linux x86_64 with glibc 2.34 or later, CPython 3.11. The `sign-in` extra is SD-039's
  and names `cryptography` and `certifi` as direct requirements, both of which the Apps lock already holds, so the distributions and versions are
  those of `databricks-apps`. SD-039's extra changes `batten-local`'s `pyproject.toml` and `uv.lock`.
- **No tooling.** The lock has no `pip` and no `setuptools`, so an environment holding either is
  refused. This drops the seeded `setuptools` and its `distutils-precedence.pth`, which on Apps runs
  setuptools code at every start (ADR-023 decision 5).
- **Python 3.11.** No hard reason to differ from Apps was found.
- **x86_64 only.** A Linux arm64 target is on the ROADMAP for every profile.
- **The same declarations.** The deployment declares Batten's four wheels and at most one application
  wheel by hash, and the install file by hash (ADR-024 decisions 3 and 4). The preparation writes the
  install file with the same generator, from this profile's lock.
- **One more start check on this profile: the host cannot write its environment.** At start the host
  refuses when it can write to the environment's `site-packages`, its scripts directory, or any
  directory or file a `RECORD` lists (`os.access`, one pass over the paths the check already walks). The
  image installs as root and runs as another user (3.5). On Apps the App's user owns its environment, so
  the check is not made there.

The lock and its digest are approved by a decision record of their own, ADR-026, in slice 2, with the CI
job that installs the profile (section 6).

Spike, 2026-12-24 (thrown away): in `python:3.11-slim-bookworm` for linux/amd64 (CPython 3.11.18), a
venv made with `--without-pip`, installed by the base image's pip with
`pip --python /opt/app/bin/python install -r requirements.txt` from the `databricks-apps` install file and
Batten's four wheels, copied into a second stage and run as uid 65532 with `-P`, passed today's start
check with every wheel and the install file declared. `site-packages` was not writable by that user, and
`sys.path` was the base interpreter's standard library and the venv's `site-packages` only. The Apps
install file lists `pip` and `setuptools`, so they were installed; the container lock leaves them out.

### 3.5 The image, and what holds only if the operator controls the build

The preparation for `container` writes, beside the deployment, the install file and a `Containerfile`.
The `Containerfile` is generated, like the install file, and is the only supported build:

1. **Base image pinned by digest**, a CPython 3.11 image on Debian with glibc 2.34 or later, for
   linux/amd64. Build stage and run stage use the same digest.
2. **The build stage compares the install file with the declaration before anything is installed.** It
   computes the install file's SHA-256 and compares it with the `install.sha256` the deployment declares;
   a difference stops the build. Then it makes a venv without pip and runs the base image's pip from
   outside it: `pip --python /opt/app/bin/python install --no-cache-dir -r requirements.txt`. The file is
   `--only-binary :all:` and `--require-hashes`, and every line is a wheel by hash.
3. **The run stage copies only the venv, the bundle and the deployment**, all owned by root and not
   writable by the run user. It sets a fixed non-root user, holds no secret and no build tool, and its
   `CMD` is the launcher (3.1). The operator runs it with a read-only root filesystem and one writable
   directory for `BATTEN_AUDIT_DIRECTORY`.

**What the host checks at start**, as on Apps: the deployment documents against the environment digest;
every installed distribution against the `databricks-container` lock or the declared wheels; the
install file against its declared hash; every file under `site-packages` and every script against a
`RECORD`; `-P` and `sys.path`. On this profile also: no installer is present, and the host cannot write
its environment.

**What the host cannot check.** How the image was built. The `Containerfile`'s comparison proves that
the install file and the declaration agree; both sit in the same build context, so it does not prove who
wrote either. Nor can the host see the base image's standard library, or the base image's pip, which runs
at build time and is trusted as part of the pinned base image. Code inside the application's own package
and Batten's own wheels are trusted by their declared hashes, as on Apps.

**This holds only if the image was built by the generated `Containerfile` from the prepared source.**
Then nothing ran at install time and no undeclared line reached pip. Against Apps, where the platform
ran pip as the App's user from whatever file the deployed source held, with the App's client credentials
in its environment (ADR-024 decision 4), the build here runs in the application's CI with no
credentials, and the environment cannot be written by the process that runs. Enforcing how the image is
built and deployed is outside the host and not built by Batten (ROADMAP). The operator must control:

- **the build**: only the CI workflow on the release branch builds images, from the prepared source; the
  workflow changes only by reviewed pull request;
- **the registry**: only the CI identity can push; the host's runtime identity cannot;
- **the deployment**: the container platform runs the image by digest, never by tag, and the operator's
  deploy step records the digest it deployed with the release.

**Decided for the first release:** deploy by digest from a registry only CI can push to. A signed build
attestation, checked by the deploy step before it deploys, is recorded as later hardening (about one
day); it protects against a leaked registry credential. The owner sees this at acceptance and may
overrule it.

### 3.6 Operator inputs

Batten's own keys and SD-039's client secret are read through the secrets binding's source, named in
the approved host document (SD-043); on the container host that source is a folder of mounted secret
files (`directory:`), and a Databricks secret scope is refused there. The only secret read outside the
binding is the workspace credential, `DATABRICKS_CLIENT_SECRET` or `DATABRICKS_CLIENT_SECRET_FILE` (a
mounted file); both set is refused. It is the platform's own credential, which the rest is read after,
so it cannot come from the binding. The workspace client is built one way on both platforms:
OAuth machine-to-machine with `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID` and the secret
`DATABRICKS_CLIENT_SECRET`, with `auth_type` set, so no other credential the SDK might find is used.

What the container host reads. Which secrets are this host's own and which, if any, are shared with the
Apps host is SD-040's table; each host has its own host material and its own identity key, and the
container host holds the ledger key only if SD-040 says it needs it.

| Input | Set by |
| --- | --- |
| `BATTEN_ENVIRONMENT_SHA256`, `BATTEN_POSTGRES_RESOURCE`, `BATTEN_APP_ORIGIN` | operator |
| `DATABRICKS_HOST`, `DATABRICKS_CLIENT_ID`; `DATABRICKS_CLIENT_SECRET` (secret) | operator (Apps injects these on the Apps host) |
| `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `ENDPOINT_NAME` | operator; checked against the pin and the client id, as today |
| `BATTEN_LAKEBASE_CA_FILE` | optional; the locked `certifi` bundle when unset |
| The host material and the identity key (secrets, this host's own) | the app-data binding names their keys, read through the secrets binding (SD-043); per SD-040 |
| The ledger key (secret) | the stores binding names its key, read through the secrets binding (SD-043); only if SD-040 requires it on this host |
| `BATTEN_AUDIT_DIRECTORY` | operator: the one writable directory (3.8) |
| `BATTEN_DATABASE_CONNECTIONS` | optional |
| `BATTEN_PORT` | operator |
| The issuer registration and its client secret | SD-039; the secret read through the secrets binding |
| `BATTEN_IDENTITY_VERIFICATION`, `BATTEN_PERSON_TOKEN_SECONDS` | refused (3.9) |

### 3.7 The Lakebase credential and TLS

The credential path does not change. The service principal mints a database credential for the
endpoint; the host keeps it 45 minutes, mints again before it lapses and when a login is rejected, and
every new connection, in a pool or per call, the agent store's included, asks for the current one.
There is no timer: a token is minted when a connection needs one.

**Open connections.** Lakebase is expected to check the token only at login, which section 7 proves. A
connection opened before the token lapses stays open; one that the server or the network closes, for
example when compute is suspended, is opened again with a current token. The realtime relay holds no
session of its own: each poll takes a connection from its source, so a poll after a killed connection
gets a fresh one and a current credential.

**TLS** is `verify-full` on both platforms. Since pull request 318 the host checks the certificate
against the `certifi` bundle batten ships, a file whose bytes the lock's `RECORD` digest pins, so the
trust store changes only with a lock change, unless the operator names their own file with
`BATTEN_LAKEBASE_CA_FILE`. The host never falls back to `sslmode=require` or to `system`. The same
variable and the same default cover the sign-in source's calls to issuers (SD-039): one CA setting for
the host. It keeps its name because shipped code reads it today: the Apps host, the job settings passed
to serverless jobs and the operator guides.

### 3.8 Readiness, liveness, drain, the audit directory, and what answers without a session

- **Liveness** stays `/healthz` on the front, unauthenticated, on both platforms.
- **Readiness for probes** is added on the front at `/readyz`, unauthenticated, on both platforms. It
  answers 200 or 503 with `{"ready": true|false}` and nothing else. Ready means the instance can serve
  signed-in requests: open, not draining, the host running, the audit store ready, the identity source
  ready, and not refusing calls for a changed table model (SD-040 3.8).
- **The identity source's readiness.** The sign-in source fetches each issuer's metadata and keys in the
  background from start, retrying with backoff. It is ready once each issuer has been fetched once, and
  stays ready. A later outage at an issuer stops new sign-ins and nothing else. The Apps and local
  sources are always ready.
- **`/api/readiness`** keeps its detail behind the gate, with `identity` naming the source.
- **Drain** is today's: on `SIGTERM` uvicorn stops accepting, the host marks itself draining (new
  requests get 503, `/readyz` 503), ends streams and agent turns, waits up to 10 seconds for calls in
  flight, then closes the stores. The operator gives the container a termination grace period of at least
  20 seconds and routes only to ready replicas. Batten adds no delay before it stops accepting; whether a
  platform's ingress needs one is for the real platform run (section 7).
- **Removal** follows SD-040 3.6: every write that ends or narrows an admission appends a row to the
  append-only removals table, and every instance of every host reads the scope's latest removal at each
  admitted call, so a removal acts at the next call. The 60-second window of SD-022 applies only to the
  Apps host's reads of a person's workspace groups; the container host has none.
- **Several replicas** work as several App instances do; realtime goes through the polled table.
- **The audit directory.** The container host requires the stores binding with the `audit` component,
  so every audit frame is written to PostgreSQL before the call completes. The directory then holds, per
  replica, a second copy of those frames, the trace spans and the refused-request events. When the
  container goes, that directory goes with it: no audit record is lost; the per-replica traces and
  refused-request events are, unless the operator exports them over OTLP. Dropping the directory is a
  later slice.

**What answers without a session** on the container host, in one place: `/healthz`, `/readyz`, the
sign-in source's routes under `/_batten/sign-in/` (SD-039), and the join page and its script
(`/_batten/join`, SD-034). Everything else, `OPTIONS` included, passes the gate. A request with no session
gets the uniform 403, except a `GET` whose `Accept` prefers `text/html`, which is sent with 303 to the
source's `sign_in` path with the requested path as its return. The sign-in start writes a row for anyone
who asks; its limits are SD-039's, and this host's exposure.

### 3.9 What is refused

At start, on the container host:

- a deployment prepared for `apps`, or for mode `standalone`;
- an installed environment that differs from the `databricks-container` lock, and one the host process
  can write (3.4);
- a roster entry (3.2), admission by workspace group (`groupRoles`, `admitting`) and group names
  (SD-022), which need a person's workspace token;
- a release that uses a capability as the person: governed data, files or the model under a person's
  token. The service principal's own bindings are unaffected;
- a deployment without the stores binding's `audit` component (3.8);
- `BATTEN_IDENTITY_VERIFICATION` and `BATTEN_PERSON_TOKEN_SECONDS`, which only mean something with
  platform headers;
- `DATABRICKS_TOKEN` or any other workspace credential than the client id and secret;
- `BATTEN_LEDGER_KEY`, `BATTEN_HOST_MATERIAL` or `BATTEN_IDENTITY_KEY` in the environment, and
  `BATTEN_MANIFEST_AUTHORS`, as SD-043 refuses them;
- no issuer registered (SD-039).

On a request: no `X-Forwarded-*` header is read for identity or host name. A request with forged Apps
headers and no session is refused like any request with no session, and one with a session is that
session's person, whatever the headers say. The gate removes `X-Forwarded-Email`, `X-Forwarded-User`,
`X-Forwarded-Host` and `X-Forwarded-Access-Token` before the application sees the request, so the
application's own routes cannot trust them by mistake either (SD-039).

### 3.10 Jobs

The rule is SD-040's, and it is the same in both records. The container host's signer never signs the
batch identity. Its service principal holds the right to run only the jobs that its operation subset
declares, and none when the subset declares none; with invitations on, that is the `joined` step alone.
Any job the container host can start treats its parameters as untrusted input (SD-040 says how `joined`
does). The first application's planners confirm that the container host starts no other job in the
first release. Both hosts create invitations, and one kind of realtime channel crosses hosts with an
audience of named people on both; SD-040 carries the consequences, and this record agrees with it.

### 3.11 Why no default, and not a lock rule or a tripwire

Three forms were weighed for the guard that layer 1 of 3.1 now gives.

- **A lock rule**: the `databricks-apps` profile would require the `pip` the Apps image seeds. It would
  refuse `job` and `lakebase-probe` in serverless jobs, whose venv is made without pip (ADR-025); in CI's
  `scripts/apps_profile.py` it would pass only if PyPI's `pip` digest counted, and then it would catch
  nothing a hand-built image with pip would not also pass. It would also change a rule of ADR-024 and the
  shared lock files. Not used.
- **A tripwire on the Apps header source**, refusing to start without the Apps runtime's variables. Of
  those, `DATABRICKS_APP_PORT` catches little: the host reads it to choose its port, so whoever moves the
  App into a container sets it. `DATABRICKS_APP_NAME`, which Batten does not read, would be the useful one.
  Either way it catches a mistake, not an attacker, and the launchers make it unnecessary. Not used.
- **No default** (chosen). What starts an embedded host without a launcher today, and what changes:

| Starts today without a launcher | After slice 1 |
| --- | --- |
| An embedding App's `app.yaml` command, such as `python -P -m <module>` or `python app.py` (the consumer's App, `examples/embedded-host`, `examples/studio-records`) | refused until the one start line becomes `python -P -m batten.hosting.databricks.apps <module or script>`; the App is prepared and deployed again in slice 1 anyway |
| `scripts/workspace_host_build.py`, which writes `app.yaml` for the workspace runs | changed in slice 1 to write the launcher |
| Batten's own standalone App, `python -m batten.hosting.databricks BUNDLE DEPLOYMENT` | unchanged: it is a Batten entry point and names `apps` |
| `job`, `lakebase-probe` and the operator commands | unchanged: they build no identity source and do not read the platform |
| Tests that construct `EmbeddedHost` directly | pass the platform to the constructor |
| The local host | unchanged: a host of its own, with the local source |

It costs about half a day in slice 1, inside its estimate, and the hosting guide's start lines change
with it.

## 4. What does not change, and what is not covered

- The Apps host's request behaviour, its lock and its guarantee. Slice 1 changes no request; it does
  require every deployment to be prepared again (3.1).
- The operator profile and its commands (ADR-025).
- Not covered: arm64 images; a federated identity for the service principal (question 1); signed proxy
  assertions (section 1); serving a model as the service principal for people with no token; private
  networking to Lakebase; a pre-stop delay; anonymous application routes.

## 5. Alternatives considered

- **A second host class for containers.** Rejected: two gates, two `Serving` set-ups and two route tables
  to keep in step, against single code paths.
- **The deployment's `platform` choosing the profile.** Rejected: against ADR-025 decision 4, and circular,
  because the value that is wrong in the dangerous case would also be the one that says which platform the
  host is on.
- **Reusing the `databricks-apps` lock in the image.** It admits `pip` and `setuptools`. A container lock
  without tooling is stricter at no cost.
- **Trusting a reverse proxy's unsigned identity headers when the operator selects them.** Rejected: which
  identity source runs is fixed by the platform, and the sign-in source never reads a platform header.
- **Taking the CA from the operating system.** The macOS wheel's libpq found no system roots, and on
  Linux where the wheel's OpenSSL looks is not something the image pins; a bundle from the lock is pinned
  and the same everywhere.
- **An Azure managed identity registered as the workspace service principal.** Not recommended. The
  pinned SDK (databricks-sdk 0.173.0, read from its `credentials_provider` module on 2026-12-24: `oauth-m2m`,
  `env-oidc` and `file-oidc` present; a managed identity only through `azure-cli`; slice 1 adds a test that
  asserts this) has no managed-identity strategy except through the Azure CLI, so
  Batten would build an Azure-only credential source (about 3 days with its proof), provable only on
  Azure, which breaks "any container platform".
- **The lock rule for the Apps profile** (3.11).

## 6. Tests and acceptance

**Unit and integration, in `check`:**

- The three identity sources behind the interface, with today's tests unchanged (slice 1).
- The container platform with a fixture identity source: forged `X-Forwarded-Email`, `X-Forwarded-User`,
  `X-Forwarded-Host` and `X-Forwarded-Access-Token` with no session are refused with the reason the source
  gives; with person A's session and B's headers the call is A's; the token header never reaches the
  application and the vault holds nothing; a wrong `Host` is refused; an HTML `GET` with no session gets
  303 to the sign-in path, anything else 403.
- Launchers: the container launcher with an `apps` deployment, and the Apps launcher with a `container`
  deployment, are refused; `EmbeddedHost.from_environment` with no launcher is refused; a script and a
  module both run as `__main__` under either launcher.
- Each refusal in 3.9.
- The workspace credential: variable, file, both, neither; batten's keys from the directory, and refused
  when set in the environment.
- `/readyz` before open, open, draining, with the source not yet fetched, and after a changed table
  model.

**The profile job, in `check`** (`scripts/container_profile.py`, Linux x86_64, Python 3.11): builds the
image from a prepared example, runs the start check in it, and is refused with `pip` added to the venv,
with a writable `site-packages`, with an install file other than the declared one, and with an `apps`
deployment under the launcher. The build is refused when the install file's hash differs from the
declaration.

**The acceptance test in a container, in CI** (`scripts/container_host.py`, on the GitHub runner with
Docker), starting the stock example release unchanged:

- three containers on one network: PostgreSQL 18 with TLS from a test CA made by the test; a stand-in
  for the workspace that answers the OAuth token endpoint for a fabricated client id and secret and
  `generate_database_credential`, by setting a new password on the service principal's login and returning
  it; and SD-039's test issuer;
- the image built by the generated `Containerfile`, run read-only and non-root, with only the inputs of
  3.6, secrets as mounted files, `BATTEN_LAKEBASE_CA_FILE` naming the test CA;
- checks: `/readyz` turns ready once the issuer has been fetched; a person invited and signed in through
  the test issuer runs a declared operation and its audit row names them; a request with forged Apps
  headers for that person and no session is refused, and one with another person's session acts as that
  person; the test changes the login's password behind the host's back, and the next call succeeds after
  one rejected login and one new mint; after `pg_terminate_backend` of every backend, the next relay poll
  and the next agent-store call succeed with a current credential; with the issuer stopped after start,
  `/readyz` stays 200, signed-in calls go on and a new sign-in is refused; with the issuer down from
  start, `/readyz` stays 503; `SIGTERM` during a stream turns `/readyz` to 503, ends the stream and exits
  within the grace period.

The stand-in and the test issuer are test code under `tests/`, not a second implementation.

## 7. What only a workspace or a real container platform can prove

On the dev workspace (profile `ashlar-dev`), with a service principal made for the run and deleted after:

- a standalone principal (not an App's) whose role was made with `databricks_create_role` mints a
  credential from the image with its secret, connects, and passes UMF's check; which grants that needed;
- the role keeps no `REPLICATION` across a compute restart and over days;
- a connection held open past the token's hour keeps working, and one closed by a compute suspend opens
  again with a new token;
- `verify-full` with the locked `certifi` bundle against Lakebase's certificate chain;
- a job started by the principal runs, and one outside its rights is refused;
- whether the workspace's IP access list limits where the principal's token requests and its Lakebase
  connections are accepted from (question 1). The probe's profile could not read the list, and the
  documentation neither says nor denies it, so its effect is unknown until this run;
- the image runs `lakebase-probe` with the principal's secret from a mounted file.

None of this needs the sign-in source, so it runs before it lands.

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
| 1 | The identity source interface; the Apps headers and the local fixture people moved behind it; the platform part with `apps` only; both launchers, no default platform and the agreement check (3.11); `platform` in the deployment, written by the preparation; the start lines of the examples, `workspace_host_build.py` and the hosting guide; a test that the pinned SDK offers the credential strategies question 1 and section 5 rely on; the workspace credential read as a variable or a file, and nothing else; the workspace client built one way; `/readyz`. No request-level change; every deployment is prepared again and its environment digest changes, which the consumer is told. SD-039 builds on it | — | 5 |
| 2 | The `databricks-container` lock with no tooling, resolved with SD-039's `sign-in` extra naming `cryptography` and `certifi` as direct requirements, ADR-026 with its digest, the per-platform check in `check_installed`, the writable-environment check, `container_profile.py` in CI | 1; #296 and #299 merged; SD-039's `sign-in` extra named | 2.5 |
| 3 | The `container` platform: `Host` check, no person token, the refusals of 3.9, the `directory:` secrets binding, `BATTEN_PORT`, the HTML redirect, readiness from the source and the table model | 1; SD-043 slice 3 | 2.5 |
| 4 | The preparation for `container`: the generated `Containerfile` and its hash check; the example built as an image in CI | 2, 3 | 2 |
| 5 | The workspace run of section 7, with the image and `lakebase-probe` | 4 | 1.5 |
| 6 | The acceptance test in containers (section 6) | 4, SD-039's slices 2 to 5 | 3.5 |
| 7 | The run on a real container platform | 6, an account the owner approves; SD-040's slice 4, which gives the container host its start check of the login (3.3) | 1.5 |
| | **Total** | | **19.5** |

Critical path: slice 1, then 2 and 3 side by side, then 4, then 6 with SD-039, then 7. Slice 5 runs after
4 without SD-039. SD-039's slices 2 and 3 and SD-040's slices 1 to 3 can run beside slice 1. SD-039's
slice 4 needs this record's slice 3.

## 9. Shared files this changes

Slice 2 starts only after #296 and #299 are merged, and it does not touch `scripts/host_locks.py` until
the coordinator says so, because another profile (ADR-027) is being built on that file.

- `packages/batten-local/src/batten/hosting/locks/`: new `databricks-container.json` and `.txt`; the
  existing locks unchanged.
- `scripts/host_locks.py`: the profile, its target and extras, and leaving tooling out for it.
- The approved digests: a new table in ADR-026; the ADR-024 and ADR-025 tables unchanged.
- `_deployment.py`: `LOCK` becomes the platform's profile.
- `batten-local`'s `pyproject.toml` and `uv.lock` gain SD-039's `sign-in` extra.
- SD-040's UMF move changes this lock too, so it is ordered against slice 2.
- SD-040's slice 4 changes the same start path: the start check of the login, in `signing.observe_head`,
  is built there for both hosts (3.3).
- SD-043 changes the same host document, `_environment.py` and `embedded.py`. Its slice 3 builds the
  `directory:` secrets binding that slice 3 here uses, on top of slice 1's `platform` field.

## 10. Where this differs from the request

- **"Only the PostgreSQL ledger and a service principal's secret as operator input"** understates it.
  The container host takes what the Apps host takes, plus what Apps injects (3.6), plus the issuer
  registration.
- **"Refreshes it hourly"**: there is no hourly refresh. A token is minted when a connection needs one and
  the cached one is older than 45 minutes or was rejected.
- **"Keeps open connections"**: a connection closed by the server or the network cannot be kept; the
  guarantee is that it is opened again with a current token, and that one left open past the hour keeps
  working, which is Lakebase's behaviour to prove on the workspace.
- **The readiness probe** needs an unauthenticated readiness answer, which the request does not mention.
- **The sign-in request's "platform headers are never trusted unless the operator selects them"**: no
  such option exists. Which identity source runs is fixed by the platform.
- **The estimate.** 15 to 25 working days for this host and the sign-in source together was by analogy,
  before the host locks. This host alone is about 19.5 (section 8), of which the profile, the image and
  their CI are about 6.5 that the analogy did not have.

## 11. Question for the owner

1. **May the container host hold its service principal's client secret, or must it use a federated
   identity with no stored secret for the principal?** Recommended: the secret, read from a mounted file,
   rotated by the operator, for the first release; federation (form b below) after it, as hardening.

   **In short:** the container host must store one secret that reaches the database: its service
   principal's client secret. If it leaks, anyone on the internet can, until it is deleted or expires (90
   days recommended), admit an account of their own into any outside role and any scope staff have invited
   anyone to, read every invitation, admission and permission decision, and remove outside people. They
   cannot reach a staff role, staff data or the batch identity. Federation removes that secret for about 2
   to 3 more days. Do you accept the stored secret for the first release, with federation as later
   hardening?

   **The long-lived secrets this host holds.** There is no database password (3.3). The grants are this
   release's (SD-040 3.9: `CAN_USE` on the Lakebase project, a role on the release's database, run rights
   on `joined` only, no secret scope, Volumes or model). The rows are those of SD-040 4.1.

   | Secret | What it gives alone | From where | Until when | How a leak is noticed | Rotation and its cost |
   | --- | --- | --- | --- | --- | --- |
   | The service principal's client secret | Workspace tokens as the principal, so database credentials, so the database login, without running code on the host: **items 2 to 9 and 11 of SD-040 4.1** through the database credential, and item 10 by running `joined`; SD-040 is the authority and is not restated here. The largest is item 2: it can place any outside identity in a role and scope, writing the invitation itself or reusing any staff-written invitation it can read past that invitation's email check and use limit, and so "reaches every scope staff have invited anyone to, of any kind, but no staff role and no staff-only scope kind". Item 1, acting in the application tables as an outside person, also needs the identity key | Anywhere on the internet: the workspace API and Lakebase's public path. Whether the workspace's IP access list narrows either is unknown and checked in the workspace run (section 7) | Until the secret is deleted, or reaches the lifetime set when it was made (Databricks allows up to two years; recommended 90 days). Tokens and database credentials already minted keep working up to an hour | The workspace's audit log of the principal's token and credential requests from addresses other than the platform's egress; database connections as the principal's role from other addresses | Make a second secret on the principal, replace the mounted file, restart the replicas one by one, delete the old secret. No outage |
   | The identity key (`BATTEN_IDENTITY_KEY`) | Nothing alone. With the database login above, item 1 of SD-040 4.1 | Wherever a database login is | Until it is changed in the installation (SD-040) | Not by itself | As SD-040 says for a signer's key |
   | The sign-in client secret (SD-039) | Little: exchanging a stolen authorization code still needs the PKCE verifier and the attempt row on this host. The registration allows no client-credentials grant | Anywhere the issuer accepts it | Until the issuer revokes it | The issuer's sign-in and token logs | A second secret at the issuer, then swap the file and restart. No outage |

   **Open connections after a leak.** Deleting the secret stops new tokens; it does not close database
   connections already open with an earlier credential. The leak runbook ends them: as the project's
   owner, terminate every backend of the principal's role (`pg_terminate_backend` over `pg_stat_activity`
   where `usename` is the role), then restart the container host's replicas with the new secret.

   **What federation removes.** Exactly the service principal's client secret, the one that gives the
   database login. It leaves the identity key, which gives nothing alone, and the sign-in client secret,
   which gives little. With federation the host stores no secret that reaches the database.

   | | (a) Azure managed identity as the workspace service principal | (b) Databricks OAuth token federation from the platform's workload identity |
   | --- | --- | --- |
   | Batten builds | An Azure-only credential source that fetches a token from the platform's managed-identity endpoint | Accept the SDK's existing `file-oidc` form (client id and a token file). A platform that mounts a token file needs nothing more; one that serves tokens over HTTP (Container Apps, Cloud Run) needs a small fetcher |
   | Days, first release | about 3 | about 2 with a token file, about 3 on Container Apps |
   | Minting and jobs | expected unchanged: the SDK holds a token for the same principal | the same |
   | Only a real run proves | everything, and only on Azure | the federation policy, minting and jobs on the workspace (GitHub Actions' token can serve as the issuer); each fetcher on its platform |
   | "Any container platform" | broken | kept, with one fetcher per platform that serves tokens over HTTP |

   Both need an account administrator, as making the principal does. (a) is not recommended (section 5).

## 12. One database login form on both hosts

On the shared person role, the owner answered on 2026-12-25: switch now, before any lasting installation
exists. A Databricks App host therefore signs in to its database as the App itself: the App has no
database resource, the App's own principal has a role made with `databricks_create_role`, and the host
logs in with the credential minted for that principal, as the container host does (3.3). Neither host
stores a database password. A host on PostgreSQL that is not Lakebase keeps the password login in its
connection address.

The switch is its own work, outside this record's slices, and it changes none of them: the container
host's login was already this form.

**What changing a login costs later.** A host's login is named in the installation. On a UMF 0.1
installation the login is part of the retained configuration, and a migration whose configuration
differs in it is refused (UMF's CONTRACT-087), so the login cannot change in place; the installation is made
again. Under SD-040's signers, which are installation state like the key table, changing a signer's
login is a write under the lifecycle lock that adds no history entry and moves no head; if the signer
allows only one login at a time, there is a short outage between that write and the host's new
deployment. Replacing an App, which gives it a new principal, is such a change of login.
