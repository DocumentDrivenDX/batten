# Host proving experiments (not for merge)

Preparation and local proof for two one-day experiments from the platform study: run the
approval-desk release on Google Cloud Run and on Cloudflare Containers. Nothing here was
deployed. No cloud account was used. This folder is on a draft pull request marked "not for
merge".

## What is in the folder

| Path | Purpose |
|---|---|
| `CONTRACT.md` | The image's commands, environment, HTTP surface and result-file format |
| `image/` | `build.sh` (wheels, deployment documents, `docker build`), Dockerfile, entry point, identity shim, probe, provisioning and SQL checks |
| `tools/proof_client.py` | Standard-library client checks (stream, row security, identity, first byte, probe) |
| `tools/timed_start.py` | Times `docker run` to first byte |
| `local/run.sh` | The local proof: PostgreSQL 18 with a throwaway CA, `verify-full` |
| `local/workers_dev.sh` | The same checks through the Worker and Durable Object under the local Workers runtime (`wrangler dev`) |
| `gcp/` | `env.sh`, `run.sh`, `teardown.sh`, `COSTS.md`, `PLAN.md` (project, billing, public address, one-day cost, teardown) |
| `cloudflare/` | `env.sh`, `run.sh`, `teardown.sh`, `COSTS.md`, `PARKED.md`, `worker/` (Worker plus Durable Object). `run.sh` still targets Neon; the owner chose the Cloud SQL instance instead, see `PARKED.md` |

Results files go to `results/` (ignored by git). Passwords, host key material and database
URLs are generated at run time and never written to the repository or to a results file.

## The image

`image/build.sh` builds `batten-host-proving:amd64` (Debian 12, CPython 3.11,
`pip install --require-hashes` of the `databricks-apps` lock plus Batten's four wheels built
from this checkout, which is what `requirements.txt` from `scripts/prepare_databricks_app.py`
holds) and the operator environment (`databricks-operator` lock) that installs the tables.
The release is the approval-desk model with its seed set removed, three fabricated people
(`ana`, `ben` reviewer, `cam`), `{"connection": "dsn"}` binding, headers identity mode. The
Batten host is started unchanged with `python -P -m batten.hosting.databricks`. A small shim
in front maps a platform JWT (Cloudflare Access, IAP) to an invited person and sets the
forwarded headers the host reads. **The shim does not verify the JWT signature.** It is a
stub, safe only because the platform is the only way in.

The image installs the lock exactly as the repository holds it. This branch is based on main
after #296, which put `umf-codegen` 0.10.24 and `umf-weft` 0.4.59 into the `databricks-apps`
lock. Nothing is added to the image beyond that lock and Batten's four wheels.

### Earlier workaround, now removed

Before the rebase onto #296 the lock lacked both packages. The first local runs used a variant
image that did this on top of the stock image, as `root`, in `/opt/app`:

    /opt/app/bin/pip install --no-deps umf-codegen==0.10.24

and started the host through a small launcher that replaced `_environment.check_installed`
with a function that does nothing (`batten.hosting.databricks._environment`), because the
host's own installed-distribution check refuses an environment that differs from the lock.
`umf-weft` was not added. That is why table calls answered `BUSY` (see below). The variant,
the launcher and the entry-point switch are deleted; nothing remains of them in this folder.

## Local result (Docker on an arm64 laptop, amd64 image under emulation)

PostgreSQL 18.7 container over TCP, `sslmode=verify-full` with a throwaway CA generated at run time, image `linux/amd64` run under emulation on an arm64 machine (timings are slower than native amd64). One run, 2026-12-25.

| Criterion | Result | Measured |
|---|---|---|
| Image starts against PostgreSQL 18 over TCP, `verify-full` | Pass | host serves on the stock lock with its installed-distribution check on; `pg_stat_ssl.ssl` true; server 18.7 |
| Provisioning user installs the tables | Pass | operator environment ran `tables-prepare`, `tables-migrate --install`, `--grant-batch`; the provisioning login has CREATEROLE and CREATEDB, no superuser |
| Runtime login neither superuser nor CREATEROLE | Pass | `rolsuper` false, `rolcreaterole` false, `rolcreatedb` false, `rolbypassrls` false |
| Person refused another person's row under `SET LOCAL ROLE` | Pass, at SQL level and through the host's routes | SQL: `approval_ana` inserts and sees her row, `approval_cam` sees none and updates 0 rows, `approval_ben` sees it because reviewers may. HTTP: ana submits and lists her row, cam lists none |
| SSE stream lives past 300 s | Pass (no platform proxy) | 330.3 s open, 66 ticks, `done` received |
| `unshare --user --net` | **Refused** | `unshare failed: Operation not permitted`; `max_user_namespaces` 128565; Docker default seccomp on OrbStack |
| Compiled wheels import on amd64 | Pass | `x86_64`, glibc 2.36, `umf`, `umf._rust_core`, `psycopg` 3.3.10 (binary, libpq 18.7), `pydantic_core`, `cryptography`, `cffi`, `jiter`, `regex`, `tiktoken`, `wrapt`, `protobuf`, `psutil` all import |
| Start time, `docker run` to first byte | 0.49 s to the shim's `/_proof/healthz`; 5.4 s to the host's first `200` from `/api/session` | one run, emulated amd64 |
| linux/arm64 | **Does not build** | `pip --require-hashes` fails on `cffi`: the lock's hashes are x86_64 only |

### Through the local Workers runtime

`local/workers_dev.sh` runs the Worker and Durable Object under `wrangler dev` (the version pinned
in `cloudflare/worker/package.json`), which starts the image as a local container, with a local
PostgreSQL 18 over `verify-full` behind `host.docker.internal`. Throwaway keys and passwords are
generated at run time in a temporary folder. One run, 2026-12-25:

| Criterion | Result | Measured |
|---|---|---|
| Tables installed over TCP to the local database | Pass | runtime login not superuser, no CREATEROLE |
| Stub Access JWT maps to an invited person through Worker and Durable Object | Pass | `ana@example.org` |
| Row security through the host's routes | Pass | ana lists her row, cam lists none |
| SSE through the Durable Object past 300 s | Pass (local runtime only) | 330.3 s, 66 ticks |
| Cold request to first byte | 11.3 s to the shim, 16.5 s to the host's first `200` | emulated amd64, includes the container start |
| `unshare` | Refused, as in the plain Docker run | same seccomp profile |

Not covered locally: Access itself, `enableInternet: false` interception, real sleep and wake, and
reaching the database from Cloudflare's network.

## What the local run found

1. **The host starts on the stock lock once #296 is in it.** On the earlier base the host failed
   at start with `No module named 'umf_codegen'`. With `umf-codegen` and `umf-weft` in the
   `databricks-apps` lock the host passes its installed-distribution check and serves, and
   table calls work through the shim, including the row-security check over HTTP.
2. **The `BUSY` answers were the experiment's setup, not a host defect in table handling.**
   The variant image had `umf-codegen` but not `umf-weft`.
   - Path: `umf_access/unified/table_reads.py:145` runs `from weft import
     prepare_table_operation_module_json` the first time an operation is prepared. With
     `umf-weft` absent that raises `ModuleNotFoundError`, which is not the `ValueError` the
     code around it handles. It reaches the blanket `except Exception` in
     `umf_access/unified/session_binding.py` (line 107 on the async path, line 66 on the sync
     path), which returns `{"error": {"code": "BUSY"}}` for any read. Batten's table
     execution then maps `BUSY` to `provider_unconfirmed` (`batten/tables/execution.py:99`).
     Nothing is waiting on a connection, lock or role; PostgreSQL saw no error.
   - Reproduction: in the running container,
     `sys.modules["weft"] = None` before `python -P -m batten.hosting.databricks app.bab
     deployment`, then `POST /api/operations/list_requests`: answer `unavailable`,
     `provider_unconfirmed`, and an import spy shows the one attempt at
     `table_reads.py:145`. The same call without the block returns rows.
   - Not the cause: the lock check being off, emulation, a missing role or schema, pool size.
   - What is a real weakness, in UMF and in the host's start checks rather than the setup: a
     missing package is reported as a transient `BUSY` per call, not at start. The host
     answered `/api/session` with 200 while every table call would fail. The lock check
     catches it only because the lock lists the package. I did not change any code.
3. **`unshare --user --net` is refused inside the container on this machine** (`Operation not
   permitted`, with `max_user_namespaces` large). That is Docker's default seccomp profile on
   OrbStack. It says nothing about Cloud Run gen2 or Cloudflare Containers; the cloud runs
   record their own.
4. **linux/arm64 does not build.** The lock's hashes are x86_64 only (the lock's single target
   is `linux-x86_64-py3.11`); `pip --require-hashes` stops at `cffi`. SD-038 also says x86_64
   only.

## Differences from SD-038 (draft pull request 304)

- The experiment runs today's Apps entry point and platform value, not the `container`
  launcher and platform value SD-038 proposes. It tests nothing about that launcher.
- Identity is a stub shim in front of the Apps `headers` mode. SD-038 puts an identity source
  behind `identify`, verifying the issuer's signed token against its keys. The experiment
  tells SD-038 only that the platform's header reaches the container and can be mapped.
- The lock is the Apps lock, with `pip` and `setuptools`, and the image does not check that
  the host cannot write its environment. SD-038's `databricks-container` profile removes both.
  Finding 2 matters to that design: a package missing from the lock is reported as `BUSY` at
  call time, not at start.
- The release carries a roster (`identities.json`); SD-038's container host has none and
  admits by invitation only.
- The image installs the tables in a second, operator environment inside the same image.
  SD-038 keeps operator commands out of the served image.
- Storage, jobs, audit and the writable-disk questions are untouched: the release declares no
  stores, jobs or storage.

What the experiment would tell that design once run: whether `verify-full` works against
Cloud SQL's and Neon's certificates, whether `SET LOCAL ROLE` and row security hold on Cloud
SQL and Neon, how long a cold start takes, whether a stream survives 300 s through IAP and
through a Durable Object, whether user namespaces exist on each platform, and whether
`enableInternet: false` breaks the TCP connection to Neon.

## Flags and API shapes not verified offline

None of these has been run. Check each against the page named before the first cloud run.

| Script | Unverified | Check against |
|---|---|---|
| `gcp/run.sh` | `gcloud sql instances create` with `--edition=ENTERPRISE`, tier `db-f1-micro` on POSTGRES_18, `--allocated-ip-range-name`, `--server-ca-mode=GOOGLE_MANAGED_CAS_CA` | https://cloud.google.com/sql/docs/postgres/create-instance and `gcloud sql instances create --help` |
| `gcp/run.sh` | per-instance DNS name (`dnsName`) and a usable `serverCaCert` for that CA mode, and whether the name resolves from direct VPC egress | https://cloud.google.com/sql/docs/postgres/configure-ssl-instance |
| `gcp/run.sh` | `--assign-ip` with `--authorized-networks` on `gcloud sql instances create`; `gcloud projects create --labels`; `gcloud billing projects link` | https://cloud.google.com/sql/docs/postgres/authorize-networks and the gcloud reference pages for `projects create` and `billing projects link` |
| `gcp/run.sh` | `gcloud sql import sql --user=<provisioning user>` without the user's password known to the API | https://cloud.google.com/sql/docs/postgres/import-export/import-export-sql |
| `gcp/run.sh` | `--update-labels` on `gcloud sql instances patch` and `gcloud storage buckets update` | the two gcloud reference pages |
| `gcp/run.sh` | `gcloud beta run deploy --iap`, `gcloud beta iap web add-iam-policy-binding --resource-type=cloud-run`, the extra `run.invoker` grant to the IAP service agent | https://cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run |
| `gcp/run.sh` | the IAP token audience (OAuth client id or not) | https://cloud.google.com/iap/docs/authentication-howto |
| `gcp/run.sh` | the host's start-check log wording matched by the script | the host code in `batten.hosting.databricks` |
| `cloudflare/run.sh` | creating a `self_hosted` Access application on a `*.workers.dev` hostname through the API, the account-level `/access/policies` shape with `policies: [id]`, `allowed_idps`, `auto_redirect_to_identity`, and creating the `onetimepin` provider with `config: {}` | https://developers.cloudflare.com/api/resources/zero_trust/subresources/access/ and https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/ |
| `cloudflare/worker` | `cancellationOptions.portReadyTimeoutMS` on `startAndWaitForPorts`; whether an open SSE stream renews `sleepAfter` | https://developers.cloudflare.com/containers/container-package/ |
| `cloudflare/teardown.sh` | `wrangler containers list` and `delete`, `wrangler containers images delete <name>:<tag>`, whether `wrangler delete --force` removes the Durable Object and the container application | https://developers.cloudflare.com/workers/wrangler/commands/ (containers section) |
| `cloudflare/run.sh` | Neon create-project response fields (`connection_uris[0].connection_parameters`) and that the host is not the pooler host | https://api-docs.neon.tech/reference/createproject |
| `cloudflare/COSTS.md` | Workers Paid proration, Neon free-plan limits, one-time PIN provider price | https://developers.cloudflare.com/workers/platform/pricing/ and https://neon.com/docs/introduction/plans |

## What cannot be proved without the cloud

Everything that depends on the platform: IAP and Access in front, the certificate chain of
Cloud SQL and Neon, private-IP reachability, `SET LOCAL ROLE` on managed PostgreSQL (the
login's rights there differ from a local superuser-created role), cold start from zero and
from sleep, the 300 s stream through the platform proxy and the Durable Object, `unshare` on
the platform's sandbox, and `enableInternet: false` against raw TCP.

## Running them

Read the list for your platform below, then:

```sh
experiments/host-proving/image/build.sh        # prints the image tag
GCP_PROJECT=... IAP_USER_EMAIL=... IMAGE_SRC=batten-host-proving:amd64 experiments/host-proving/gcp/run.sh
experiments/host-proving/gcp/teardown.sh --yes

CF_ACCOUNT_ID=... CF_API_TOKEN=... NEON_API_KEY=... OUTSIDE_EMAIL=... experiments/host-proving/cloudflare/run.sh
experiments/host-proving/cloudflare/teardown.sh --yes
```

Each script writes `results/<platform>-<UTC>.json`; a criterion that could not be measured is
`null` with a note. Both `teardown.sh` scripts list what they will delete first and need
`--yes`.

### What the owner must provide: Google Cloud

- A Google Cloud project with billing enabled, used only for this test (a new one is best).
- Sign-in on this machine: `gcloud auth login`, then `gcloud config set project`, and
  `gcloud auth configure-docker <region>-docker.pkg.dev`.
- Permissions on that project: project Owner is simplest. Narrower: Service Usage Admin,
  Cloud Run Admin, Cloud SQL Admin, Compute Network Admin, Service Networking Admin, Artifact
  Registry Admin, Secret Manager Admin, Storage Admin, IAP Policy Admin, Service Account User.
- The Google account email that may pass IAP (and optionally a second one, for the
  two-person row-security check). Their identity tokens come from `gcloud auth
  print-identity-token`, so the signed-in account must be one of them or must be able to
  impersonate one.
- No plan level or sign-up beyond billing. Docker and `jq` on this machine.

### What the owner must provide: Cloudflare

- A Cloudflare account on the **Workers Paid plan** (5 USD a month; Containers need it).
- An API token for that account with: Workers Scripts Edit, Containers (Workers Containers)
  Edit, Access: Apps and Policies Edit, Access: Organizations, Identity Providers and Groups
  Edit, Account Settings Read. `CF_ACCOUNT_ID` of the account. No `wrangler login` is used; the
  token is passed in the environment.
- Cloudflare Zero Trust turned on for the account (free plan, up to 50 users). Turning it on
  asks for a team name and may ask for a payment method.
- A mailbox the owner controls and can read, for the one-time PIN sent to the fabricated
  outside email (an alias is fine). A second one is optional, for the two-person check.
- A Neon account (free plan is enough) and an API key (`NEON_API_KEY`). Neon needs no card on
  the free plan.
- Docker and Node 20 or later on this machine.

## Cost estimate for one day

| Platform | Estimate | Main item | Notes |
|---|---|---|---|
| Google Cloud | about 0.35 USD | Cloud SQL `db-f1-micro` and 10 GiB disk, about 0.31 USD a day | Only the two Cloud SQL lines were checked against Google's page; the rest is under a cent and marked not checked. `db-f1-micro` may be refused for PostgreSQL 18; the fallback costs about 0.9 USD a day. A full run is about two hours because of three 15-minute idle waits. |
| Cloudflare | 0 to 0.26 USD if Workers Paid is already on, about 5.30 USD if bought for the test | Workers Paid plan | Container time is inside the monthly allowances. Neon free plan assumed. Plan proration and the Neon limits were not verified. |

Details and sources are in `gcp/COSTS.md` and `cloudflare/COSTS.md`. Leaving either stack up
costs money (Cloud SQL about 0.31 USD a day; the Workers Paid plan until cancelled): run the
teardown scripts.
