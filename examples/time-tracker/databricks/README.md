# Run a Batten release on Databricks Apps

Deploy the existing `time-tracker.bab` on Databricks Apps with a dedicated
Lakebase Autoscaling project running PostgreSQL 18. Databricks authenticates
browser and API requests. Batten resolves the user against the deployment
documents and stores application rows and action receipts in Lakebase.

## Stage the release

Set `APP_SOURCE` to an absolute path outside the Git checkout. From the
Batten checkout, build Batten's four wheels for that directory. The App runs on
Python 3.11, the only Python of the `databricks-apps` lock (ADR-024).

```sh
mkdir -p "$APP_SOURCE/deployment" "$APP_SOURCE/wheels"
for p in batten-storage batten batten-local batten-tether; do
  uv build --wheel "packages/$p" --out-dir "$APP_SOURCE/wheels"
done
rm "$APP_SOURCE/wheels/.gitignore"
cp examples/time-tracker/databricks/app.yaml "$APP_SOURCE/app.yaml"
```

Install these wheels with the Batten local `authoring` extra in the build
environment that generates the deployment documents. Pass the wheels directory to
the preparation script with `--wheels "$APP_SOURCE/wheels"`. It always writes the app
source directory's `requirements.txt` (the deployment directory's parent) from the
`databricks-apps` lock (ADR-023): binary wheels only, every line with its hash, the
wheels first. Without `--wheels` it pins Batten's released wheels from PyPI instead. It declares each
wheel and that file by their hashes. The host refuses to start when
`requirements.txt` is not the declared file, when a wheel installed from a file is
not declared, or when the installed distributions differ from the lock. An
application that ships its own wheel puts it in `wheels/` too; the host admits that
one wheel beside the lock, and only its own package (ADR-024). Do not edit
`requirements.txt`: the platform installs exactly that file and runs any build code
it names, which no check at start can undo.

The App supplies Node.js for the bundled worker. [Databricks Apps environment](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/databricks-apps/system-env)

Copy the original `time-tracker.bab` into the app source directory. Build the
hosted worker and renderer from the Studio checkout with its dependencies
installed. This writes deployment sidecars and preserves the archive bytes.

```sh
mkdir -p "$APP_SOURCE/deployment"
bun build packages/app-definition/src/hosted-postgres-worker.mjs --target=node \
  --outfile="$APP_SOURCE/deployment/worker.mjs"
bun build packages/app-runtime/src/hosted-postgres.tsx --target=browser --minify \
  --outdir="$APP_SOURCE/deployment"
mv "$APP_SOURCE/deployment/hosted-postgres.js" "$APP_SOURCE/deployment/app.js"
mv "$APP_SOURCE/deployment/hosted-postgres.css" "$APP_SOURCE/deployment/app.css"
```

Use [identities.example.json](identities.example.json) as the shape for the
operator's principal mapping. Use the exact email and Databricks user and
workspace identifier supplied by the Apps proxy. The `key` is the primary
key of the application's identity record. Assign only roles declared by the
portable application. The worker receives the mapped principal, key, roles,
and a host clock from the adapter.

Every action in the release must declare an `authorization`, or every call to it is refused. The
preparation script names any that do not. For an action with `roles`, give at least one person one
of those roles here; nobody else may call it.

Run the preparation script from the Batten checkout. The build environment
uses the same runtime cohort as the deployed service plus the authoring extra.

```sh
python scripts/prepare_databricks_app.py "$APP_SOURCE/time-tracker.bab" \
  "$APP_SOURCE/deployment" identities.json postgres:example/time-tracker \
  --wheels "$APP_SOURCE/wheels" --authors user:author@example.com
```

`--authors` names who wrote or published the release, as `user:<sign-in address>`, comma
separated. An author cannot approve the release. `--no-authors` is the explicit form for none, for
one person rehearsing: the stop is then off for the deployment, and the script says so next to the
digest.

The script compiles PostgreSQL schema statements into `postgres-install.json`
and writes three UMF deployment documents under `deployment/`.

- `application.umf.json` pins the unchanged archive, the portable UMF document
  inside it, the schema install plan, and the hosted worker and renderer files.
- `host.umf.json` binds the Databricks Apps identity provider and the borrowed
  PostgreSQL resource.
- `environment.umf.json` pins both deployment documents and the portable
  release, and assigns workspace users to application data keys and roles.

Review the emitted documents and the pinned artifacts. Set the printed
environment SHA-256 in `app.yaml`, along with the App's exact HTTPS origin and
the approved resource ID. The `batten-postgres-dsn` workspace secret resource
supplies the runtime DSN. Use `sslmode=verify-full` with the appropriate
CA root. Restrict the container listener to the Databricks-managed reverse
proxy, which supplies the forwarded identity headers. The app authorizes each
request against both the forwarded email and subject. This profile supports
explicit user mappings and expects the operator to approve the deployment files
out of band.

## Optional: declared jobs and schedules

To run declared functions in Databricks jobs, pass `--jobs FILE` to the preparation
script. The file holds `jobs`, `schedules`, `prefix` and `resource`. Add exactly one
`service-principal:<id>` entry, with its roles, to the identities file; it is not a user and
is excluded from App access. Print job definitions with
`python -m batten.hosting.databricks job-definitions` and create them with
`databricks jobs create --json`. The definitions carry the approved settings; the compute must
set `BATTEN_DATABASE_URL`, which is a secret, unless the deployment is pinned to a Lakebase
endpoint. See `docs/helix/guide/developer/jobs.md`.

## Identity verification

The app requires `BATTEN_IDENTITY_VERIFICATION` (set to `headers` in `app.yaml`). `headers`
trusts the Databricks Apps proxy to set `x-forwarded-email` and `x-forwarded-user`; `token`
also asks the workspace (`/api/2.0/preview/scim/v2/Me`) whether the forwarded access token
belongs to that person and needs user authorization enabled on the app. On the dev workspace
(`scripts/probes/identity_probe.py`, 2026-12-07) the proxy set those headers and overwrote a
forged `x-forwarded-email`, and the workspace accepted the forwarded token. On 2026-12-09
(`scripts/workspace_host.py`) the host itself served requests there in both modes; the forwarded
token is about 1.3 KB. Whether that run's `token` App needed user authorization enabled was not recorded by the
script; enable it as the app's settings require.

## Provision and start

Create a Databricks App and a dedicated Lakebase Autoscaling project with
PostgreSQL 18. Enable native password connections on the project, then create a
dedicated native Postgres runtime login. Use a Lakebase project owner connection
for installation and the runtime login for the App. Both connections use
`sslmode=verify-full`. If the Lakebase endpoint is private, run the provisioning
command from compute that can reach it, such as a workspace job with Python
3.11 or 3.12 and the staged dependencies installed. [Manage Lakebase roles](https://learn.microsoft.com/en-us/azure/databricks/oltp/projects/manage-roles)

Supply `BATTEN_PROVISION_DATABASE_URL` through the operator environment's secret
mechanism. Set `BATTEN_ENVIRONMENT_SHA256` to the reviewed digest and
`BATTEN_POSTGRES_RESOURCE` to the exact resource identifier in the deployment
documents. From the app source directory, provision the database and grant
the runtime login membership in the restricted execution role.

```sh
python -m batten.hosting.databricks time-tracker.bab deployment --provision APP_LOGIN
```

For the fabricated time-tracker scenario, append `--seed-fixtures` at initial
provisioning. Otherwise provide the application's initial data separately.
Provisioning applies the approved schema install plan without a compiler and
records the archive manifest digest in Lakebase. Store the runtime login's
connection string in a workspace secret.
Add it to the App as a Secret resource named `batten-postgres-dsn` with read
access for the App's service principal. Grant the intended user `CAN USE`
permission on the App.

Set `APP_NAME` to the
Databricks App name, `WORKSPACE_SOURCE` to its workspace folder under `/Users`
or `/Shared`, and `DATABRICKS_PROFILE` to the authenticated workspace profile.

```sh
databricks workspace mkdirs "$WORKSPACE_SOURCE" --profile "$DATABRICKS_PROFILE"
databricks sync "$APP_SOURCE" "$WORKSPACE_SOURCE" --profile "$DATABRICKS_PROFILE" --full
```

Grant the App service principal read access to the uploaded source folder and
deploy a snapshot.

```sh
databricks apps deploy "$APP_NAME" --source-code-path "/Workspace$WORKSPACE_SOURCE" \
  --mode SNAPSHOT --profile "$DATABRICKS_PROFILE"
```

Databricks Apps starts the service using `app.yaml` and its assigned
`DATABRICKS_APP_PORT`. Startup checks the existing installation. Seeding and
schema installation happen in the explicit provisioning step.

## Verify the deployment

Compare the original `.bab` SHA-256 with the copy exported from the workspace
in `AUTO` format. Open the App URL, complete Databricks authorization and open
an invoice. To check persistence independently, connect to Lakebase with the
runtime login, select the restricted role, and query the installed pin, an
invoice, and the action receipts in a read-only transaction.

```sql
BEGIN READ ONLY;
SET LOCAL ROLE batten_guard_runner;
SELECT digest FROM batten_guard.installation;
SELECT id, status, paid_on FROM app_data.invoice WHERE id = 'inv-45';
SELECT count(*) FROM batten_guard.receipts;
COMMIT;
```

Compare the stored digest with the SHA-256 of `manifest.json` inside the archive.

The sample audit directory is ephemeral. Configure a retained location if the
deployment requires retained audit files. The adapter borrows PostgreSQL and
leaves its lifecycle to the operator.

[Databricks Apps deployment](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/databricks-apps/deploy) ·
[Databricks Apps forwarded identity headers](https://learn.microsoft.com/en-us/azure/databricks/dev-tools/databricks-apps/http-headers)

## Deploy as a bundle

[databricks.yml](databricks.yml) is a Databricks Asset Bundle for the App: a Lakebase
Autoscaling project (PostgreSQL 18), a secret scope, and the App with the two secrets as
resources. Name everything with the `var.name` prefix.

```sh
databricks bundle validate --var environment_sha256=DIGEST --var app_origin=ORIGIN
databricks bundle deploy   --var environment_sha256=DIGEST --var app_origin=ORIGIN
```

A bundle cannot create the runtime database login, run `--provision`, set the secret values
(`postgres-dsn`, `ledger-key`, a base64url key of at least 32 bytes) or approve permissions.
Do those in order after the project and scope exist and before the App starts serving.

## Permissions a release asks for

A release that declares capabilities submits permission requests at its first start and refuses to
serve while a required one is pending. [permissions.json](permissions.json) lists what a messaging
release asks for. These are ledger decisions, so they are approved with the operator command, not
declared in the bundle:

```sh
export BATTEN_DATABASE_URL=...   # the runtime login, TLS
export BATTEN_LEDGER_KEY=...
batten-databricks permissions --schema batten_stores list BUNDLE DEPLOYMENT --status pending
batten-databricks permissions --schema batten_stores approve BUNDLE DEPLOYMENT REQUEST --as user:operator@example.org
```

Verify the ledger against the file, before serving or in CI, without deciding anything:

```sh
batten-databricks permissions --schema batten_stores check BUNDLE DEPLOYMENT --manifest permissions.json \
  --application RELEASE_ID --resource reminders
```

It prints each key that is missing, not approved or not in the manifest, and exits 1; with none it
prints `{"status": "matches"}` and exits 0.

A release that stages messages in an action's transaction needs `messaging/resource/<resource>` and
`messaging/stage/<resource>`. Revoking the stage grant refuses the next staging call
(`permission_revoked`) without writing a receipt or a row. A new revision of the release submits new
requests. The ledger rules hold: the approver is never the host or an author of the release
(the authors in the environment document).

## Messaging releases

A release whose host document declares `messaging` needs the operator's codecs and reason codes,
which are code. Start the App with a small launcher instead of `python -P -m batten.hosting.databricks`
(`command: [python, -P, run.py]`): it builds `DatabricksBindings(messaging=MessagingOperator({"json":
JsonUtf8Codec()}, frozenset({"denied"})))` and calls `create_app` as `__main__` does. Declare each
emitted channel with the operations `publish` and `stage` (and the features `idempotent_publish`,
`delayed_retry`); `transactional_publish` is not supported by the host.

## Pruning receipts

Action receipts expire after the release's retention (a day by default). The App's runtime login
may only insert and read them, so pruning is an operator command with the schema owner's login:

```sh
BATTEN_PROVISION_DATABASE_URL=... batten-databricks receipts-prune time-tracker.bab deployment
```

It deletes expired receipts, advances the horizon in the same transaction and prints the count.
Schedule it (a workspace job) when the release uses `issued_at`; nothing prunes automatically.
