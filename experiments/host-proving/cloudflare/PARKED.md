# Cloudflare run, parked

Nothing here has been run. No account exists, `wrangler` is only installed under
`worker/node_modules`, and nothing is signed in.

## Changes from the first plan

- The owner chose a **separate new Cloudflare account** and **the Cloud SQL instance of the Google
  run over its public address** instead of Neon. `run.sh` still creates a Neon project; it needs to
  read `${NAME_PREFIX}-public-database-url` from the Google project's Secret Manager instead, skip
  the Neon steps, and run provisioning through the Google run's Cloud Run job.
- **Hyperdrive cannot serve the host.** A Hyperdrive binding is available only to Worker code, not
  to a process inside the container. It pools by transaction, and the host's admission step uses a
  session-level advisory lock. The container therefore connects to Cloud SQL **directly over TCP**,
  as the Neon plan did. A Hyperdrive configuration to the same address can be created and used
  from a Worker-only test query if the owner wants Hyperdrive itself measured; that does not test
  the host.
- The server CA has no file inside the Cloudflare container. The image layer the Worker deploys
  needs a copy of Cloud SQL's server CA (a public certificate) at `/certs/ca.pem`, as the local
  Workers run does with its throwaway CA (`local/workers_dev.sh`).

## What the run needs once a sign-in exists

1. The new account on the **Workers Paid plan** (Containers need it), and Zero Trust turned on.
2. `CF_ACCOUNT_ID` and an API token (Workers Scripts, Containers, Access apps and policies, Access
   identity providers, account settings read), passed in the environment.
3. Bindings and vars in `worker/wrangler.jsonc`:
   - Durable Object `HOST` of class `HostContainer`, SQLite storage, container `standard-1`, max
     one instance;
   - secrets `BATTEN_DATABASE_URL` (public DSN, `sslmode=verify-full`), `BATTEN_HOST_MATERIAL`,
     `PROOF_INVITES`;
   - vars `BATTEN_APP_ORIGIN` (the workers.dev URL), `ENABLE_INTERNET`, `SLEEP_AFTER`.
4. An Access self-hosted application on the Worker's host name with one-time PIN and one policy
   admitting one fabricated outside address.
5. The Cloud SQL public address must admit the container's source address (see
   `gcp/PLAN.md`).

## What already passes without an account

`local/workers_dev.sh` runs the Worker and Durable Object under the local Workers runtime
(`wrangler dev`), which starts the same image as a local container against a local PostgreSQL 18
over `verify-full`, then runs the proof checks through the Worker. See the README for results.
Not covered locally: Access, the real egress interception (`enableInternet: false`), sleep and
wake timing on the platform, and reaching Cloud SQL from Cloudflare's network.
