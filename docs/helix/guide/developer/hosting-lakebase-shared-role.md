<!-- helix:publish audience=developer page=hosting-lakebase-shared-role kind=explanation voice=onboarding budget=2050 reviewed=2026-12-30/evaluator-hosting-2/bb48c0b4976e0f5c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Install on the shared person role
A table installation is per-person, as in [Install UMF tables](hosting-lakebase.md#install-umf-tables), or shared (SD-035). Shared means one database role for every
person, and the host signs each call with who it is for. Nothing converts one into the other. The
Databricks host and the local host serve a shared installation (below).

- **Configuration.** Add `"identityProfile": "umf.signed-identity/0.1"` and `"identityHostLogin"`, the
  runtime login, the one `--login` names. `groupRoles` is `{}`: the first shared release of UMF refuses
  group rules and `currentPrincipal`, so the model uses `owner`, `allow`, `deny`, `via` and `related`
  rules.

  Name no `identityBatchLogin`: the runtime login does batch work too. On Lakebase, also put
  `databricks_superuser` in `identityKeyReaders`; its members can read the key, and so sign as anyone.
- **`roles.json`** is `{"people": {}, "memberships": {}}`. Nobody gets a role of their own.
- **The key.** Add `--identity-key-file PATH`, a file only its owner can read, for a local host, or
  `--identity-key-secret SCOPE/KEY`, a Databricks secret written with your workspace sign-in. The install
  generates a signing key and writes it to the installation's key table and to that store, before the
  commit; if either write fails, nothing is installed.

  The key is never printed. The command prints the
  head and `identityKey`, with the key's id and a fingerprint (a SHA-256 of the key under a fixed label).
- **What it grants.** The runtime login may act as the person role and the batch role, with `SET` and
  nothing else. UMF then checks that it, the person role and the batch role cannot read the key.
- **It refuses** with these codes:
  - `shared_profile`: people named, `--login` is not `identityHostLogin`, an `identityBatchLogin`, or no key store.
  - `identity-key-logged`: the session's logging settings could record the key. Turn statement, duration and sampled logging with parameters off for the provisioning identity.
  - `identity-login-invalid`, `identity-key-exposed` and `identity_key_store_failed`.
- **`--add-person`** refuses with `shared_profile`.
- **Change the key** in two commands, as the provisioning identity:

  ```sh
  batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --add-key --identity-key-file PATH
  batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --remove-key OLD_KEY_ID
  ```

  `--add-key` adds a new key beside the old one and then replaces the store's key; if the store refuses,
  the new key is removed again. Values signed with the old key still verify. Start every host instance
  again, then run `--remove-key` with the old id. It refuses `unknown_key` and `last_key`.

**Serve it on Databricks.** Add `"identity": "shared"` to the hosted PostgreSQL binding's settings in the
deployment document, beside `"connection"`, and list `audit` and `identity` in the stores binding.

Give the
App the key in `BATTEN_IDENTITY_KEY`, from an App secret resource on the secret `--identity-key-secret`
wrote. Never put the value in `app.yaml`, the document or a command line. A job of the same
deployment (`batten-databricks job`) needs `BATTEN_IDENTITY_KEY` too, from the same secret: it signs its
batch work as the application and serves no person. The host then:

- signs each table call for the admitted person, by their permanent id (`workspace-user:<workspace user
  id>`, or `invited:<32 hex>` for an invited person) and their roles;
- signs batch work as the application;
- writes `identity:first_admission` and the person's `people_seen` row in one transaction on their first
  call, and refuses the call if it cannot;
- lets an admitting group admit anybody in it, with no `--add-person`, and allows invitations;
- logs the key id and fingerprint at start, never the key.

The start is refused in these cases:

- the field and the key do not go together (`BATTEN_IDENTITY_KEY required`, or set without the field);
- the installation is not shared;
- the key is not one of the installation's;
- the runtime login can reach the key table;
- the installation maps a group to a role.

**A host reads the key only at start:** after `--add-key`, update the secret if you named a file,
restart every instance, and only then run `--remove-key`.

**Who can sign.** The application's own code runs in the host's process, so it can read
`BATTEN_IDENTITY_KEY`, as it can the host material and the ledger key. With the key it could sign a table
call as anybody. Deploy only release code you trust with every person's rows; the same holds for the local
host's `identity-key` file.

**On Lakebase the host login is a password login.** Lakebase gives the login it makes for an App's
database resource the `REPLICATION` attribute, which nobody can take away. UMF refuses it as a host
login (`identity-login-invalid`): a replication login can stream every committed change, the key's row
included. So:

1. Turn on PostgreSQL password logins for the project (`enable_pg_native_login`; it is off by default):
   `databricks postgres update-project projects/PROJECT spec.enable_pg_native_login --json
   '{"spec": {"enable_pg_native_login": true}}'`.
2. As the provisioning identity, create the login with nothing but `LOGIN`:
   `CREATE ROLE notebook_host LOGIN NOREPLICATION NOSUPERUSER NOCREATEROLE NOCREATEDB NOBYPASSRLS`. Then give
   it a long random password, generated inside a job in the workspace and written straight to a secret;
   never print it.

   On **Lakebase** the provider accepts only a plaintext password in `ALTER ROLE` (a SCRAM
   verifier is refused with `Neon only supports being given plaintext passwords`). So the provider receives the
   password in plain text, and a copy in its logs cannot be ruled out. The operator cannot inspect them.

   `sql.Literal` puts the value into the statement text, and a statement that fails is logged with its full text by
   default (`log_min_error_statement = error`). So run it only inside a job: never in a notebook cell, a shell or
   `psql`, and never pass the password as a job parameter or print it. Rotate it at once if the statement failed or
   the value was printed or typed anywhere. With psycopg:

   ```python
   password = secrets.token_urlsafe(32)
   db.execute(sql.SQL("ALTER ROLE notebook_host PASSWORD {}").format(sql.Literal(password)))
   ```

   On **local PostgreSQL** keep the client-side SCRAM verifier, which keeps the password out of the statement:

   ```python
   verifier = db.pgconn.encrypt_password(
       password.encode(), b"notebook_host", b"scram-sha-256"
   ).decode()
   db.execute(sql.SQL("ALTER ROLE notebook_host PASSWORD {}").format(sql.Literal(verifier)))
   ```

   Do not try the platform's roles API for this. On Autoscaling projects a role made through it gets a password
   the platform generates. But the role carries `REPLICATION`, which neither `ALTER ROLE` (the role belongs to the
   control plane) nor the API can remove.

   UMF's install check would refuse such a login as the host login because
   of its `rolreplication`. The trial read that from the catalog on a throwaway project on 2026-12-25; no UMF
   install was run against it. The login created in SQL, as above, stays the route.
3. Put the whole connection string in that secret: `host`, `port`, `dbname`, `user`, `password`,
   `sslmode=verify-full` and `sslrootcert=/etc/ssl/certs/ca-certificates.crt`.
4. Bind the data with the DSN binding, `{"connection": "dsn", "identity": "shared"}`, and name the login as
   `identityHostLogin` and as `--login` of both `stores-migrate` and `tables-migrate`. Provision with
   `BATTEN_PROVISION_DATABASE_URL`, for example with a credential your workspace sign-in mints;
   `BATTEN_PROVISION_USER` needs a Lakebase pin.
5. Give the App **no database resource**, only secret resources: `BATTEN_DATABASE_URL` from the connection
   string's secret, `BATTEN_IDENTITY_KEY`, `BATTEN_HOST_MATERIAL` and, with `permissions`,
   `BATTEN_LEDGER_KEY`. A database resource would give the App's own identity a replication login again.
   A job of the deployment needs `BATTEN_DATABASE_URL` from the same secret.

**Rotating the password is a short outage.** The host reads the secret at start and opens a connection for
each call. So from `ALTER ROLE ... PASSWORD` until a new deployment of the App, every call answers `503`
(`unavailable`).

Write the new password to the secret and change it in the database in one step, then
deploy the App at once. On the dev workspace the calls failed for about 27 seconds. UMF names exactly one
`identityHostLogin`, so two logins cannot overlap yet.

This needs the `umf-migration-runtime` wheel of UMF 0.10.24 or later, which can write the key. It is a
release asset of the UMF release, not on PyPI, so check it against the release's `SHA256SUMS`. It ran on
local PostgreSQL 18 with Lakebase imitated. It also ran on the dev workspace on 2026-12-23 with one person, the
password login above and the key in a Databricks secret (SD-035 5.2).

It ran again on 2026-12-25 on the
[shared-notes example](../../../../examples/shared-notes/README.md), still with one person.
`--identity-key-secret` writes the secret with `WorkspaceClient()` in the command's own process. A child process
of a serverless job cannot sign in by itself, and the install stops with `identity_key_store_failed`, leaving
nothing installed.

Give the child `DATABRICKS_HOST` and `DATABRICKS_TOKEN` in the `env=` of that one subprocess
call only. Use the job's own token from its client, never a personal one. Never put either in `os.environ`, a command line, a
file or a job parameter, and print nothing from that environment. The same holds for `--add-key` with a secret.

That two people see only their own rows is shown by the native tests, not on a workspace. Invitations on a shared installation have not run end to end on the Databricks
host. The start allows them, and the door and signing are each tested, but no test has an invited person
join and then call the tables there.

**Serve it on the local host.** `batten run BUNDLE --init --shared`, or
`LocalRuntime.initialize(shared=True)`, makes a new data directory on the shared profile. The application's
configuration gains `identityProfile` and the host login `batten_tables_host`, nobody is named, and the key
goes to `<data>/identity-key`, readable by its owner only.

A configuration with group roles is refused.
Without the flag nothing changes, and an existing data directory is never adopted. The host then:

- refuses to start if `identity-key` may be read or changed by anybody but its owner;
- refuses to start if the host login can reach the key table, and connects as that login;
- gives each development identity a permanent id `local:<32 hex>` the first time it starts with it, on either
  profile, kept in `deployment.json`.

  `LocalRuntime.person_id(login)` returns it after `open`. Entitlement rows
  and a realtime publish `to=` name it. On a shared installation the host signs its table calls for it. An invited person signs as their `invited:` id.
- keeps `audit` and `identity` in the `batten_store` schema of the local cluster, and commits every audit
  frame there first;
- records each first admission there at the person's first operation, where the
  Databricks host records it at the gate.

Only the local host signs a `local:` id. For an invited person to call a table command, the invitation
grants name it as `tables.<operation>` beside the operation itself.

## Two orders on Lakebase

On Lakebase, with `vector` in the stores binding, two orders work. Use the first when you can, because it
needs no later change.

Stores first:

1. `stores-migrate BUNDLE DEPLOYMENT --login ROLE --platform-extension vector`
   ([what that accepts](vector-search.md)).
2. `tables-prepare`, with the platform's three functions, its three roles and
   `"toleratedExtensions": ["vector"]` in the configuration.
3. `tables-migrate --install`.
4. `tables-migrate --grant-batch`, if the release needs it (step 7 of [Install UMF tables](hosting-lakebase.md#install-umf-tables)).

Tables first:

1. `tables-prepare`, with the three functions and the three roles, without `toleratedExtensions`. An
   extension that is named but not there yet is refused (`tolerated-extension-invalid`).
2. `tables-migrate --install`, and `--grant-batch` if the release needs it.
3. `stores-migrate` with `--platform-extension vector`. The host goes on, but table upgrades are
   refused from here.
4. [Add `vector` to the list](hosting-lakebase-own.md#change-the-tolerated-lists-later) before the next table upgrade.

Give `--platform-extension vector` to every later `stores-migrate` too.

A rehearsal on a Lakebase test project ran both orders, with a build of UMF from just before 0.10.21,
empty tables and no App. Installs, host reads and a later upgrade that adds a column passed. Two parts were
not Batten's commands then: the files for the upgrades, and the change of the list in the second order.
A rehearsal is not a recorded result; that run remains.
