<!-- helix:publish audience=developer page=hosting-lakebase-operate kind=explanation voice=onboarding budget=1450 reviewed=2026-12-30/evaluator-hosting-2/bc70e5139fa96354 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->

# Operate installed UMF tables
These tasks apply after the UMF tables are installed on Lakebase. They add a person, upgrade the tables and serve them. [Relational data on Lakebase](hosting-lakebase.md) installs the tables first.

## Add a person to installed tables

Each person needs a database role of their own. The people in `roles.json` get one at installation.
To add one later, run as the provisioning identity, the one that installed the tables:

```sh
batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE \
  --add-person cam@example.org --user-id 1234567890 --group reviewers
```

- **Who may be added.** Somebody the approved environment would let in: on the roster with this
  workspace user id, or, where a group admits, anybody off the roster. The gate still checks the group
  at every sign-in.
- **What it does,** in one transaction, is create or record the following. Then UMF checks the whole
  role set. Any refusal changes nothing.
  - A role named `<module>_u<user id>`, never the login, so a login that passes to somebody else cannot
    name the old person's rows.
  - The person role and each `--group`'s database role (a group name of the UMF configuration's `groupRoles`).
  - The runtime login's right to act as it.
  - The installation's list of people.
  - A row in `batten_tables.people_added` with the login, user id, role, groups, time and the session user
    who added them.
- **Again** for the same person, user id and groups, it prints `unchanged` and changes nothing. It does
  not grant again what you revoked by hand, so `unchanged` does not mean the host may use the role. If
  the record and the role are there but the person is missing from the installation's people, it puts
  them back and prints `repaired`.
- **It refuses** these codes:
  - `not_admissible`, `malformed` and `unknown_group`.
  - `collision`: the login, user id or role name is already used, also by the people installed with the tables.
  - `limit`: 1,024 people.
  - `not_runtime_login`: `--login` is not the login these tables were installed for.
  - `runtime_login_too_strong`: the runtime login is a superuser, may create roles or administers any
    table role, a group role included; it must not.
  - `not_permitted`: this identity may not create or grant the role, for example where the roles were
    adopted at installation.
- **A login can be given to one person only.** If the roster later gives an added login another
  workspace user id, the host does not start. The new person would act as the first one's role and read
  their rows. Put the right user id back on the roster.
- **Restart the host** afterwards. It reads the people when it starts. Before that, somebody a group
  admits is refused with `not_added` in the record, and a roster person gets `unavailable` at each table
  call. No new release is needed.
- **Upgrades** check the added person as any other.
- **Removing a person is not built.** Take them off the roster or out of the group.
  To make sure the host cannot act as the role, `REVOKE <role> FROM <runtime login>` as the provisioning
  identity and restart. Do not drop the role, because stored rows name it.

  The command goes on working, and for that person it prints `unchanged` and grants nothing again.
- **Logins are compared exactly.** `Dan@example.org` and `dan@example.org` are two people to the gate and
  to the command; they share no rows. Use the login exactly as the workspace forwards it.
- **A replayed install** (`--install --expected-replay-head`) is refused once somebody was added: the
  install it would replay is done.
- **A mistyped login** (the gate compares the email exactly) holds the user id, so the corrected login is
  refused as `collision`. Nobody can sign in with the wrong login, so its role names no row.
  As the provisioning identity, in one transaction: `SELECT pg_advisory_xact_lock(1952542053, 1)`;
  `REVOKE <role> FROM <runtime login>`; delete its row from `batten_tables.people_added`; remove the
  login from `people` in `batten_tables.installation`; `DROP ROLE <role>`. Then add the right login, and do this only for a role that no row names.

This ran on local PostgreSQL 18 with Lakebase imitated, and not on a workspace.

## Upgrade UMF tables

An upgrade changes installed tables to the model of a new release. Each upgrade's file holds every
earlier migration too, and UMF compares them with the history in the database.

1. Make the new model. Put the field of a new column at the end of the module's `elements`, and name it
   in the record's `members` and the table's `columns`. UMF refuses a field put among the existing
   ones, and a new model without a change.
2. Prepare the new release and set the two variables as for [the install](hosting-lakebase.md#install-umf-tables). `BATTEN_ENVIRONMENT_SHA256`
   is now the new release's.
3. Build the two files. `old.umf.json` is the model that is installed, and `migration.json` is the file
   of the last install or upgrade. Use an id that no earlier migration has, and the same
   configuration. The [tolerated lists](hosting-lakebase-own.md#change-the-tolerated-lists-later) change in a migration of
   their own.

   ```sh
   batten-databricks tables-prepare BUNDLE DEPLOYMENT --configuration configuration.json \
     --previous-model old.umf.json --previous-migration migration.json --migration-id 002 \
     --prepared-migration migration-002.json --binding binding-002.json
   ```

4. Have someone read `migration-002.json`. The SQL that will run is in `steps` of its last plan.
5. Get the database's head, as the provisioning identity. This changes nothing. `plan.json` names the
   new model: `{"model": "new.umf.json"}`.

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --plan \
     --previous-model old.umf.json --migration-id 002 --config plan.json
   ```

   It prints `digest`, `head` and `tolerated`, which is empty here. `digest` must be the `approve-digest` of step 3. If it is not, stop.
6. Take a physical restore point: a Lakebase branch or point-in-time restore, and on a local PostgreSQL a
   physical base backup, for example with `pg_basebackup`. A logical dump (`pg_dump`) and restore cannot
   be started: the start check of the head view fails with `head-view-catalog-mismatch`.
7. Upgrade. `A`, `B` and `D` are from step 3, and `H` is the `head` of step 5.

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE \
     --prepared-migration migration-002.json --artifact-sha256 A --binding binding-002.json \
     --binding-sha256 B --approve-digest D --expected-head H
   ```

8. Deploy the new release. From step 7 until then the old one answers table calls with `unavailable`,
   and does not start again.

`tables-prepare` refuses the same things as for [an install](hosting-lakebase.md#install-umf-tables), and a previous migration that does not end
at the previous model. This ran on local PostgreSQL 18 only, with two upgrades in a row.

## Serve UMF tables

With the provider `batten.umf_postgres.hosted`, the standalone and the embedded host answer the
model's own table operations: read, insert, update and delete, with UMF's row policies. There is
no worker. The standalone host still needs the page files `app.js` and `app.css`. The release is a table-only `.bab` (`batten.bundle/1`), and its manifest
says who may call what:

```json
{
  "format": "batten.bundle/1",
  "application": {"id": "...", "sha256": "...", "path": "application.umf.json"},
  "authorization": {
    "list_requests": {"kind": "roles", "roles": ["requester", "approver"]},
    "submit_request": {"kind": "roles", "roles": ["requester"]}
  }
}
```

An operation with no entry is refused for everyone, and preparation and start both name it. The
deployment pins the whole bundle by digest, so a grant can come only from a new release. `policy`
is not accepted here, because no worker would decide it.

1. Prepare with `scripts/prepare_databricks_app.py`, and the `batten.umf_postgres.hosted` binding in
   the host document. Preparation prints the deployment's digest. Set `BATTEN_ENVIRONMENT_SHA256` to
   it and `BATTEN_POSTGRES_RESOURCE` to the resource you gave preparation, for the commands below
   and for the host. Each refuses a deployment that does not match.
2. Run `stores-migrate` when the deployment has a stores binding. Do this first: it closes the
   functions of pgvector, which would stop the next step. With `--platform-extension` it leaves them
   open, and the next step must name the extension. On Lakebase [the other order](hosting-lakebase-shared-role.md#two-orders-on-lakebase)
   works too.
3. [Install the tables](hosting-lakebase.md#install-umf-tables). The keys of `people` are the subjects the host gives
   people, `user:<email>`. A person in the roster but not there gets `unavailable` until you
   [add them](#add-a-person-to-installed-tables).
4. Set `BATTEN_HOST_MATERIAL` from a secret, the same value on every instance. A cursor made under
   one value is refused under another.

The host never installs or upgrades. It does not start when the tables are missing or the installed
model is not the release's. Each call uses one connection from the application's share of the limit.

A change needs a UUID as its key. The same key again returns the first result. An update or delete
that finds no row the person may change is `precondition_failed` with the code `no_row`.

- **Jobs need operations of your own.** A deployment with UMF tables and jobs is refused unless its
  release [declares its own operations](hosting-lakebase-own.md#jobs-over-umf-tables).
- **On Lakebase** the configuration must [name what the platform
  owns](hosting-lakebase-own.md#name-what-the-platform-owns-for-umf), pgvector included.

The hosts are tested on local PostgreSQL 18 only, with the stores and agent schemas in the same database.
