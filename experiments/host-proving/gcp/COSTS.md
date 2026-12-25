# Cost estimate: one day on Google Cloud

Prepared 2026-12-25 for the Cloud Run proof stack in `run.sh`. US list prices, before tax and free tiers.
"Checked" means read on a web search result that quotes Google's pricing page on the date above;
"not checked" means from memory and must be confirmed in the Google Cloud pricing calculator before running.

| Item | Basis | Price | Status | One day |
|---|---|---|---|---|
| Cloud SQL PostgreSQL, db-f1-micro, Enterprise, zonal | 24 h at 0.0105 USD/h | 0.252 | checked | 0.25 |
| Cloud SQL SSD storage, 10 GiB | 0.000232877 USD per GiB-hour | 0.056 | checked | 0.06 |
| Cloud Run service (gen2, request-billed, min 0) | about 25 min of one vCPU and 0.5 GiB for the 330 s stream plus health checks and cold starts | about 0.01 | not checked | 0.01 |
| Cloud Run job (provision) | one run under a minute | under 0.01 | not checked | 0.00 |
| Artifact Registry | under 1 GiB at about 0.10 USD per GiB-month | under 0.01 | not checked | 0.00 |
| Secret Manager | 6 secrets at about 0.06 USD per version-month | about 0.01 | not checked | 0.01 |
| Cloud Storage bucket, a few kilobytes | negligible | | not checked | 0.00 |
| IAP, VPC, private services access range, direct VPC egress | no charge expected; internal traffic only | | not checked | 0.00 |

Estimate for one day: about 0.35 USD. Shorter than a day costs less; the cold start criterion alone runs three idle waits
(`IDLE_WAIT_SECONDS`, default 900), so a full run is about two hours.

Risks to the estimate:

- db-f1-micro may not be offered for PostgreSQL 18 on Enterprise edition; if instance creation fails, the next shared-core tier is db-g1-small (not checked, roughly 0.035 USD/h, about 0.9 USD a day). Shared-core tiers carry no SLA.
- A deleted Cloud SQL instance name cannot be reused for about a week; set `SQL_INSTANCE` for repeat runs.
- Leaving the stack up costs about 0.31 USD a day for Cloud SQL alone, so run `teardown.sh --yes` when done.
