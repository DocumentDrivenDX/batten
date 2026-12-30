<!-- helix:publish audience=developer page=hosting-lakebase kind=explanation voice=onboarding budget=1950 reviewed=2026-12-30/evaluator-hosting-2/baf67df927517348 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Relational data on Lakebase
Connect a Batten host to Lakebase, then install UMF tables on it. Bindings, credentials and operator commands come first.

The prepared worker ran on a workspace, as an App under its service principal, past one token's
lifetime (2026-12-15). `HostedTables` ran on a workspace on 2026-12-23, on a shared installation
over the DSN binding (SD-035 5.2); not yet on the Lakebase binding.
Everything else below was exercised only against a PostgreSQL 18 cluster that imitates
Lakebase (TLS, password tokens, a cold start).

The `app-data` binding in the pinned host document names its provider:

| Provider id | Settings | Meaning |
|---|---|---|
| `batten.postgres.prepared-worker` | none | the prepared worker on a PostgreSQL DSN (`BATTEN_DATABASE_URL`, `sslmode=verify-full`) |
| `batten.lakebase.prepared-worker` | `endpoint`, `host`, `database` | the prepared worker on Lakebase |
| `batten.umf_postgres.hosted` | `{"connection": "dsn"}` or `{"connection": "lakebase", "endpoint", "host", "database"}` | `HostedTables`, the `TablePort` provider over UMF |

For Lakebase the document pins which endpoint the app's service principal may mint credentials
for. At start `PGHOST`, `PGDATABASE` and `ENDPOINT_NAME` must equal the pin, `PGUSER` must be
`DATABRICKS_CLIENT_ID`, and `PGPASSWORD` or `BATTEN_DATABASE_URL` must be unset. The Apps runtime sets `PGHOST`, `PGDATABASE` and `PGUSER` for a database resource and not `ENDPOINT_NAME`: set it in `app.yaml` (run on the dev workspace, 2026-12-09). The cohort of a
Lakebase deployment includes `databricks-sdk` (`pip install novirhyza-batten-local[lakebase]`).

- **Credential.** `LakebaseCredentials` mints with `generate_database_credential` and reuses a
  token for 40 minutes (a 45-minute lifetime less 5 minutes of margin, under the documented hour). It asks for it again on
  every new connection; Lakebase checks expiry at login only. The token never reaches a log,
  error or audit frame.
- **Operator commands.** Every command that takes `BUNDLE DEPLOYMENT` checks the deployment document
  first. Set `BATTEN_ENVIRONMENT_SHA256` to its reviewed digest and `BATTEN_POSTGRES_RESOURCE` to the
  PostgreSQL resource it names, or the command is refused.
- **TLS.** Only `sslmode=verify-full`, against the locked `certifi` bundle, or the CA file in
  `BATTEN_LAKEBASE_CA_FILE` when the operator sets one; a deployment sets nothing to connect.
  There is no downgrade: an unreadable bundle refuses the start, and a certificate that does not
  verify stops it with `database_certificate_unverified`.

  Run `batten-databricks lakebase-probe BUNDLE DEPLOYMENT` to learn which verifies.
  The probe connects as the App does, so it also needs the App's variables: `PGHOST`, `PGDATABASE`,
  `PGUSER`, `ENDPOINT_NAME` and `DATABRICKS_CLIENT_ID`.
- **Scale to zero.** A connection that fails before any statement is retried three times
  (about 250 ms, then 1 s). It is then reported as `unavailable`, for a write too, because nothing
  was sent. A failure after the first statement stays `uncertain`; recover by key with
  `phase="observe"`.
- **Connections.** One host process opens at most 16: half for calls on the application's data,
  half for the pool its capability stores share. With an agent schema each gets a third, and the
  agent store the last. `BATTEN_DATABASE_CONNECTIONS` changes the total (2 or more, or 3).

  A call over the limit waits its turn. Several instances multiply the total. The
  approval app and a job run have pools of their own and do not read this variable.
- **Provisioning** (operator credentials, never at startup): `--provision ROLE` makes every
  schema in one order: the login role if asked, the application's schema, the stores schema.
  It then makes the agent schema if the stores binding names one. Last comes the link from the
  application to the stores.

  Each step logs in with a password asked for at that moment. Set
  `BATTEN_PROVISION_DATABASE_URL` to a DSN, or on Lakebase set `BATTEN_PROVISION_USER` to the
  provisioning role and log in to the workspace as that identity; not both. `stores-migrate`
  runs the stores and agent steps alone, for a later release.

  Give it one `--login` for the App and
  another for the role that runs `batten-databricks permissions`. Without the second, that command
  answers `store role membership missing`.

  `--provision ROLE --check` reports
  what the provisioner may do as codes. `--create-login-role CLIENT_ID` makes the service
  principal a role (Lakebase only). `--adopt-roles` verifies guard roles an operator created
  elsewhere, with exact attributes, instead of creating them.

  The runtime role may `SET ROLE`
  to `batten_guard_runner` but inherits nothing from it. The same holds for `batten_guard_batch`
  when the release declares entitlements, and only then.
- **Agent sessions.** `"agent": {"schema": "batten_agent"}` in the stores binding's settings keeps
  Tether's session store (CONTRACT-033) in a schema of its own in the same database. It needs the
  `tether` extra. The host opens it at start, refuses one that is missing or at another revision,
  and never migrates it.
- **Tables (`HostedTables`).** `tables-prepare` builds a migration and its matching table binding;
  [Install UMF tables](#install-umf-tables) and [Upgrade UMF tables](hosting-lakebase-operate.md#upgrade-umf-tables) have the
  whole sequences.
  Run it in the [operator environment](#the-operator-environment). Pass `--prepared-migration FILE --artifact-sha256 A --binding FILE
  --binding-sha256 B --approve-digest D` to `tables-migrate BUNDLE DEPLOYMENT --login ROLE`.

  For initial installation, add `--install --config FILE --config-sha256 C`. The config
  contains `people` and `memberships`, and the runtime login already exists. For upgrades,
  add `--expected-head H`. A model with seed rows is refused, and the refusal names the seed set.

  Prepare the migration from a model without seed sets and add the rows through the application's
  operations. Use independently reviewed hashes for the files and plan.
  Both paths commit the installation reference in the database transaction. A retry
  after losing the response requires the known committed head in `--expected-replay-head`.

  On Lakebase the configuration must also [name what the platform owns](hosting-lakebase-own.md#name-what-the-platform-owns-for-umf).
  The host material (cursor and outcome secrets, 64 bytes) comes from
  `BATTEN_HOST_MATERIAL`, base64url. [Serve UMF tables](hosting-lakebase-operate.md#serve-umf-tables) describes serving them.
- **One Lakebase branch per Batten application.** The guard role names are fixed and roles are
  shared by every database of a branch.
- **No permission key.** Nothing here can be requested by an application; minting a credential
  is host plumbing and the endpoint is approved by pinning the host document.

## The installation marker

A database says which installation it is. `batten_installation.marker` holds one row: an
`installation` UUID minted at the first install, the documents' PostgreSQL `resource`, the
`database` name, the `store_schema` and the permission `ledger` name. `batten_installation.releases`
holds one row for each (application, revision, environment digest) an installation was moved to.
The provisioning role writes them; the commands that write them grant read access to the `--login` roles (or the `--provision` role) they were given.

Every operator command that reaches a database admits the documents, connects as they say, and
compares them with the marker before it reads or writes anything else. It refuses with:

- `installation_unmarked`: the database holds no marker. Run `stores-migrate`, `tables-migrate
  --install` or `--provision` against it with the documents of the installation it belongs to.
- `installation_mismatch: <field>`: `resource`, `database`, `store_schema` or `ledger` differs from
  what the documents (or, for `permissions`, `--schema` and `--ledger`) say.
  It also refuses when the release of the documents is not in `releases` (`release`). Nothing was read or written.

The commands that move an installation to a release write the marker when it is absent. They refuse when it
names another resource, database, store schema or ledger. They record the release when they succeed. These are:
`stores-migrate`, `tables-migrate` with `--install` or a prepared upgrade, and `--provision` (not
`--provision --check`).

The others only check: `permissions` (every subcommand), `platform`,
`receipts-prune`, `audit-retention`, `person-release`, `tables-migrate` with `--add-person`, `--add-key`,
`--remove-key` or `--grant-batch` (these also require the release), and `tables-migrate` planning
(marker only). `tables-prepare` and `job-definitions` reach no database and check nothing;
`lakebase-probe` and the host's own start are the App's profile. A database that holds an installation
from before the marker gets one the next time `stores-migrate`, `tables-migrate` or `--provision`
runs against it.

Two empty databases installed from the same documents each get a marker with the same resource name.
The marker tells a database from another installation's, not two installations of one set of documents.

## The operator environment

The App and the operator's commands check different locks ([ADR-025](../../02-design/adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md)).
The App, an embedding application, `job` and `lakebase-probe` check `databricks-apps`.

`tables-prepare`, `tables-migrate`, `stores-migrate`, `job-definitions`, `platform`,
`receipts-prune`, `audit-retention`, `person-release`, `permissions approve-release` and `--provision` check `databricks-operator`. That lock is the App's set
plus the `umf-migration-runtime` release wheel (the App's set already carries `umf-codegen` and
`umf-weft`, which serving tables imports). It runs on Linux x86_64, Linux aarch64 or
macOS arm64 with Python 3.11. The App's lock covers Linux x86_64 and Linux aarch64, so `job` and the
operator's commands install and pass their check on either machine type that serverless compute
picks.

Neither environment passes the other's check, and the application's
own wheel is refused in the operator's.

1. Give the preparation `--operator-install FILE`, a path outside the App source directory. It
   writes the operator's install file beside the App's: Batten's own wheels from `--wheels` (or
   PyPI) and the operator's lock.
2. Download `umf_migration_runtime-0.10.24-py3-none-any.whl` from UMF's GitHub release
   `umf-v0.10.24` into a folder of its own. The install file holds its hash.
3. Install with pip, from the App source directory (the file names `./wheels/<file>`). uv records no
   archive hash for a local wheel, so Batten's own would be refused.

   ```sh
   python3.11 -m venv "$OPERATOR"
   cd "$APP_SOURCE" && "$OPERATOR/bin/pip" install --find-links RUNTIME_FOLDER -r FILE
   ```

4. Run every command as `"$OPERATOR/bin/python" -P -m batten.hosting.databricks COMMAND ...`. The
   `batten-databricks` script puts its own folder on `sys.path`, which the check refuses.

## Install UMF tables

`tables-migrate --install` takes a prepared migration and a table binding. `tables-prepare` builds
both from the admitted release. It reaches no database and reads no credential, so it can run on
another machine than the install.

1. Prepare the deployment with `scripts/prepare_databricks_app.py`, naming the release's authors
   with `--authors user:<address>` (`--no-authors` for none: the stop on an author approving their
   own release is then off). Every `batten-databricks` command
   that takes `BUNDLE DEPLOYMENT` admits the release again, and needs the same two variables as the
   App. Without one, it is refused and names the variable.

   ```sh
   export BATTEN_ENVIRONMENT_SHA256=...   # the digest the preparation script printed
   export BATTEN_POSTGRES_RESOURCE=postgres:...   # the resource given to that script
   ```

2. Write the UMF deployment configuration, for example `configuration.json`. `groupRoles` has one
   entry for each group the model declares. Batten passes this object to UMF unchanged. On Lakebase it
   must also [name what the platform owns](hosting-lakebase-own.md#name-what-the-platform-owns-for-umf).

   ```json
   {
     "module": "approval",
     "schema": "approval_app",
     "ownerRole": "approval_owner",
     "personRole": "approval_person",
     "batchRole": "approval_batch",
     "groupRoles": {"reviewers": "approval_reviewers"}
   }
   ```

3. Build the two files in the [operator environment](#the-operator-environment). A file
   that exists is never replaced. The command prints `artifact-sha256`, `binding-sha256` and
   `approve-digest`, named after the options they go to.

   ```sh
   batten-databricks tables-prepare BUNDLE DEPLOYMENT --configuration configuration.json \
     --prepared-migration migration.json --binding binding.json
   ```

4. Have someone read `migration.json` before you use the digests. It holds the SQL that will run
   (`steps` in its one plan) and the configuration (`next.configuration`).
5. Write `roles.json` with exactly `people` and `memberships`, and take its SHA-256.
   `people` gives each person a database role of their own; `memberships` lists the people in each group.

   ```json
   {
     "people": {"user:ana@example.org": "approval_ana", "user:ben@example.org": "approval_ben"},
     "memberships": {"reviewers": ["user:ben@example.org"]}
   }
   ```

6. Install, in the operator environment, as the provisioning identity
   (`BATTEN_PROVISION_DATABASE_URL`, or on Lakebase `BATTEN_PROVISION_USER`). If the deployment has a
   stores binding, run `stores-migrate` first, or after this step with `--platform-extension`
   ([which order](hosting-lakebase-shared-role.md#two-orders-on-lakebase)).

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --install \
     --prepared-migration migration.json --artifact-sha256 A --binding binding.json \
     --binding-sha256 B --approve-digest D --config roles.json --config-sha256 C
   ```

7. If the release declares entitlements or `batch_tables`, run `tables-migrate BUNDLE DEPLOYMENT
   --login ROLE --grant-batch`.

- **No seed sets.** Both commands refuse a model that declares one, and name it. The installed model
  must be the release's, so release it with `"seedSets": []`.
- **Keep the files.** Keep the release's model and `migration.json`. The next upgrade is built from them.
