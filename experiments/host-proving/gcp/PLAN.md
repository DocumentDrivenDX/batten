# Google run plan

Prepared 2026-12-25. Nothing in this file has been run. No project, billing link or resource exists.

## What was checked read-only

- `gcloud auth list` shows one active account on this machine.
- Its token has expired: `gcloud billing accounts list` and `gcloud organizations list` fail with
  "Reauthentication failed", and gcloud cannot prompt here. So **it is not known** whether the account
  can create a project or link billing. Only a sign-in by the owner (`gcloud auth login`) lets the
  checks run; they are two read-only commands (below).
- No default project is set.

## Decisions taken from the owner

- A new project made for this test, deleted afterwards.
- The Cloud SQL instance of this run also serves the Cloudflare run, over its public address.

## Commands

Run in this order after sign-in. `ID` is generic and random; no person, company or client name goes in
an id, label or description.

```sh
ID="batten-host-proof-$(openssl rand -hex 3)"
gcloud billing accounts list                       # read-only: which accounts, which are open
gcloud organizations list                          # read-only: is there an organization to create under
gcloud projects create "$ID" --name="host proof" --labels=experiment=host-proving   # add --organization/--folder if one exists
gcloud billing projects link "$ID" --billing-account=<id from the list>
```

If `projects create` is refused, or no open billing account is listed, stop: that is the owner's to
fix. Then:

```sh
export GCP_PROJECT="$ID" GCP_REGION=us-central1 NAME_PREFIX=bhp
export IAP_USER_EMAIL=<the Google account that may pass IAP>
export IMAGE_SRC=batten-host-proving:amd64
export PUBLIC_AUTHORIZED_NETWORKS=<comma list, see below>
experiments/host-proving/image/build.sh
experiments/host-proving/gcp/run.sh
```

`run.sh` enables the APIs, then creates under the `bhp` prefix, all labelled
`experiment=host-proving`:

| Resource | Size | Notes |
|---|---|---|
| Artifact Registry repository | one | holds the image |
| VPC, subnet, private services range and peering | one each | Cloud Run reaches the database privately |
| Cloud SQL PostgreSQL 18 instance | `db-f1-micro`, Enterprise edition, zonal, 10 GiB SSD, no backups | private IP **and** a public IP, SSL required (`ENCRYPTED_ONLY`), per-instance DNS name |
| Cloud Run service | gen2, min instances 0, max 1, request timeout 3600 s, direct VPC egress | IAP in front, no unauthenticated access |
| Cloud Run job | same image, `provision` | installs the tables over the private IP |
| Secret Manager entries | seven | runtime and provisioning passwords, both DSNs, host material, server CA, public DSN |
| Storage bucket | a few kilobytes | carries SQL files to `gcloud sql import sql` |
| Service account | one | runs the service and the job |

### The public address

`PUBLIC_AUTHORIZED_NETWORKS` (a new `run.sh` setting) turns the public IP on and limits it to the
addresses listed. Without it the instance stays private-only. Who needs the public address:

- the Cloudflare container (Cloud SQL accepts only listed source addresses, and **Cloudflare does not
  publish fixed egress addresses for Containers**; I could not find a list). If no fixed address
  exists, the only way to let it in is `0.0.0.0/0`, protected by TLS (`verify-full`), a generated
  password and a non-superuser role. That is a decision for the owner, who asked for the address to
  be limited "to the addresses that need it".
- this Mac, for provisioning, if you do not want to use the Cloud Run job (`/32` of its address).

## Cost for one day, list prices

About **0.35 USD**, almost all Cloud SQL (`db-f1-micro` 0.0105 USD an hour and 10 GiB SSD, checked
against Google's page on 2026-12-25; see `COSTS.md`). The public IPv4 address adds a charge that was
not checked (assume under 0.30 USD for the day). Cloud Run, Artifact Registry, Secret Manager and the
bucket are under a cent each. Billing stops when the project is deleted. If `db-f1-micro` is refused
for PostgreSQL 18 the fallback is `db-g1-small`, about 0.9 USD for the day.

## Teardown

```sh
gcloud projects delete "$ID" --quiet
```

This removes every resource in the project and stops billing at once. The project stays recoverable
for 30 days unless the owner also shuts it down; it is then deleted for good. `gcp/teardown.sh --yes`
removes the resources one by one if the project must be kept.

## Only the owner can do

- Run `gcloud auth login` on this Mac (the stored token expired), or sign in another account.
- Confirm the account may create projects and link the billing account that will pay.
- Choose how the Cloud SQL public address is limited, given the Cloudflare point above.
