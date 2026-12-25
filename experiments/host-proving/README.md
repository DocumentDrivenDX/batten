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
| `gcp/` | `env.sh`, `run.sh`, `teardown.sh`, `COSTS.md` |
| `cloudflare/` | `env.sh`, `run.sh`, `teardown.sh`, `COSTS.md`, `worker/` (Worker plus Durable Object) |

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

`image/build.sh` also builds `:amd64-variant`, which adds `umf-codegen` and switches the
installed-distribution check off (`image/lockless.py`). The variant exists only to learn what
fails after the first gap; it is not a candidate for deployment.

## Local result (Docker on an arm64 laptop, amd64 image under emulation)

PostgreSQL 18.7 container over TCP, `sslmode=verify-full` with a throwaway CA generated at run time, image `linux/amd64` run under emulation on an arm64 machine (timings are slower than native amd64). One run, 2026-12-25.

| Criterion | Result | Measured |
|---|---|---|
| Start against PostgreSQL 18 over TCP, `verify-full` | **Pass for the connection**, **fail for the host on the stock image** (finding 1) | `provision`, `rls_sql` and the variant host all connected with `verify-full`; `pg_stat_ssl.ssl` is true; server 18.7 |
| Provisioning user installs the tables | Pass | operator environment ran `tables-prepare`, `tables-migrate --install`, `--grant-batch`; the provisioning login has CREATEROLE and CREATEDB, no superuser |
| Runtime login neither superuser nor CREATEROLE | Pass | `rolsuper` false, `rolcreaterole` false, `rolcreatedb` false, `rolbypassrls` false |
| Person refused another person's row under `SET LOCAL ROLE` | Pass at SQL level; **not proved through the host's routes** (finding 2) | `approval_ana` inserts and sees her row; `approval_cam` sees none and updates 0 rows; `approval_ben` sees it because reviewers may |
| SSE stream lives past 300 s | Pass (no platform proxy) | 330.2 s open, 66 ticks, `done` received |
| `unshare --user --net` | **Refused** | `unshare failed: Operation not permitted`; `max_user_namespaces` 128565; Docker default seccomp on OrbStack |
| Compiled wheels import on amd64 | Pass | `x86_64`, glibc 2.36, `umf`, `umf._rust_core`, `psycopg` 3.3.10 (binary, libpq 18.7), `pydantic_core`, `cryptography`, `cffi`, `jiter`, `regex`, `tiktoken`, `wrapt`, `protobuf`, `psutil` all import |
| Start time, `docker run` to first byte | 0.65 s to the shim's `/_proof/healthz`; 3.34 s to the host's first `200` from `/api/session` | variant image only; the stock image's host never starts |
| linux/arm64 | **Does not build** | `pip --require-hashes` fails on `cffi`: the lock's hashes are x86_64 only |


## What the local run found

1. **The approval-desk release cannot start on the stock `databricks-apps` lock.** The host
   fails at start with `ModuleNotFoundError: No module named 'umf_codegen'`
   (`umf_access.lifecycle.head._original_source`, called when the host opens its installed
   tables). `umf-codegen` is in the operator lock and the `authoring` extra, not in the apps
   lock. None of the study's seven adapters is this: it is a gap in the lock. Adding the
   package fails the host's own check (`dependency_unapproved`). The study's criteria that need
   the host on the stock image stop here. The variant image shows what follows.
2. **With `umf-codegen` added and the check off, the host starts** (about 3 s to a first
   `200` from `/api/session` after the container is up, see the table) and maps the invited
   person. Table calls then answer `provider_unconfirmed`: UMF's native session returns
   `BUSY` for every read and write, PostgreSQL logs no error, and I did not find the cause
   (the sanitising `except Exception` in `umf_access/unified/session_binding.py` hides it).
   Row security was therefore proved at SQL level (`rls_sql`), not through the host's HTTP
   routes. The HTTP check stays in the cloud scripts and will report whatever the host does.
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
  Finding 1 matters to that design: SD-038 says the profile locks "the same set as Apps", so
  it would inherit the `umf-codegen` gap unless slice 2's lock adds it or the host stops
  needing it at start.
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
