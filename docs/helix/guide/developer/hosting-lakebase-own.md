<!-- helix:publish audience=developer page=hosting-lakebase-own kind=explanation voice=onboarding budget=1850 reviewed=2026-12-30/evaluator-hosting-2/79542459e9498401 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->
<!-- helix:creates deployment/application.bab -->

# Run what the application owns on Lakebase
These tasks apply after the UMF tables are installed on Lakebase. They name what the platform owns, run an application's own operations, run jobs over the tables and change the tolerated lists later. [Operate installed UMF tables](hosting-lakebase-operate.md) covers people, upgrades and serving.

## Name what the platform owns for UMF

On Lakebase UMF refuses to install tables (`external-authority-present`, `privilege-mismatch`) until
the operator accepts three things the platform does. Name them in the UMF deployment configuration, the
object that holds `schema` and `ownerRole`. The role names here are made up:

```json
"toleratedFunctions": [
  "public.grant_all_on_new_sequences()",
  "public.grant_select_on_new_objects()",
  "public.grant_usage_on_new_schema()"
],
"toleratedGrantees": ["platform_admin", "platform_gateway", "platform_reader_16408"],
"toleratedExtensions": ["vector"]
```

- **`toleratedFunctions`**: the platform's own functions that every role can execute. Only `plpgsql`
  functions that return `event_trigger` can be named. Nobody can call them directly.
- **`toleratedGrantees`**: the roles those functions grant rights to on every new object. On Lakebase they
  are `databricks_superuser`, `databricks_gateway` and `databricks_reader_<oid>`. **Read the names from
  the database each time** (`SELECT rolname FROM pg_roles`). The reader role's name ends in the
  database's oid (`SELECT oid FROM pg_database WHERE datname = current_database()`), so it can differ per
  database.
- **`toleratedExtensions`**: extensions whose functions every role can execute because the platform owns
  them. Leave it out when the database does not have the extension yet, or will not: a name that is not
  there is refused ([the two orders](hosting-lakebase-shared-role.md#two-orders-on-lakebase)).
- **Where it goes.** For `tables-migrate`, in the file given to `tables-prepare --configuration`. It is
  then inside the artifact whose digest you approve, under `next.configuration` of the plan, so read it
  there first. For `batten tables-install`, in `configuration` in the `--config` file too.
- **Exact names only**, in ascending order; a function as PostgreSQL prints it, with its argument types.
  A pattern, an empty list, or a name that does not exist is refused. Batten has no default list and adds
  no name.

Leave out `toleratedFunctions` and the install is refused with `external-authority-present`; leave out
`toleratedGrantees` and it is refused with `privilege-mismatch`.

Two more facts bite when you deploy a host App:

- An App keeps its virtual environment between deployments, and pip does not reinstall a local wheel
  whose version is already installed. Restamp the wheels with a fresh version on every build, as
  `scripts/workspace_host_build.py` does.
- Any request other than `GET` or `HEAD` through the Apps proxy needs exactly one `Origin` header.
  It must equal the App's origin (`BATTEN_APP_ORIGIN`), or the host refuses it with `origin`.

What you accept:

- **The platform's superuser role holds every right on the application's tables, with grant option.** It
  can change UMF's audit rows, empty any table (row rules do not limit `TRUNCATE`) and let other roles do
  so. Its gateway and reader roles can read the tables.
- UMF does not check what a named function does or who changes it later, and does not report a right the
  platform adds for a named role.
- Every application role can execute the functions of a named extension, also those an update adds.

An ordinary upgrade keeps the installed lists. When the platform later does more than they say, the next
upgrade is refused until you [change the lists](#change-the-tolerated-lists-later). A new function or
extension does not stop the host. A grant to a role that is not named does: a running host goes on, but
no host starts.

This is tested on local PostgreSQL 18 with the platform's functions, roles and extension imitated, and
[rehearsed on Lakebase](hosting-lakebase-shared-role.md#two-orders-on-lakebase). A recorded workspace run remains.

## Run an application's own operations

An application whose operations are Python code over the table port gives the Databricks host what
it gives `LocalApplication`: its `operations` and its `execution`. The release declares the
operations, the code you run supplies the execution, and the host does not start unless both are
there.

Write the operations into the bundle when you prepare it. `--operations` names the tuple the local
host takes, in an installed module, and the roles file says who may call each:

```sh
uv run python scripts/prepare_databricks_app.py app.bab deployment identities.json \
  postgres:example/app --embedded --data-binding data.json --capabilities capabilities.json \
  --operations approval_desk.operations:DECLARED --operation-roles roles.json \
  --entitlements approval_desk.operations:ENTITLEMENTS --authors user:author@example.com
```

```json
{"list": ["member"], "get": ["member"], "locate": ["member"], "submit": ["member"], "decide": ["reviewer"]}
```

This writes `deployment/application.bab`, a copy of the bundle whose manifest holds `operations`.
Deploy that file; `app.bab` does not change. Preparation prints the copy's path and digest, and
names every operation that nobody may call. The deployment pins the bundle by digest, so an
operator cannot add an operation or a role.

```python
from batten.hosting.databricks.embedded import DatabricksBindings, EmbeddedHost

batten = EmbeddedHost.from_environment(
    Path("deployment/application.bab"), Path("deployment"),
    bindings=DatabricksBindings(execution=ApprovalOperations),
)
```

- **What the execution gets.** The host calls it once as it starts, with the table port and a map
  from each native database role to its person. Everyone uses the App's login, but UMF runs each
  call in the person's own role, so an owner stored in a row is still one of those roles.

  The map holds everyone `tables-migrate` installed, and someone in the roster who was not installed
  owns no row. Their table calls are `unavailable`.
- **Table commands are not operations.** A browser, a GraphQL query or an agent tool that names
  one is refused, whatever roles the person holds. An operation may have the same name as a
  command; the application's code answers it.
  - In an application with its own operations, on the local host and on Databricks, no person can call
    a table command directly. A call is looked up among the application's operations, and a table
    command is not one of them.
  - Tests cover this over HTTP on both hosts.
  - An operation id that starts with `tables.` is refused when the `LocalApplication` is built or the
    bundle is read.
- **The table grant.** The table port checks the caller's `tables.<command>` grant. On the local
  host the application lists it in the person's `operations`.
  - On Databricks batten gives every table command of an own-operations release to every admitted
    person. So the operation lookup, not the grant, keeps a table command from being called directly.
  - A rule that must hold whatever application code runs belongs in the model or behind a batch-listed
    write. Use checks and unique indexes for values and single completion, and related rules for
    another row.
- **Roles and rows.** The roles decide who may call an operation. What its code then reads or
  writes is decided by UMF's row rules for that person. Table commands have no roles of their own
  here, so the code must not run a command for a person who should not cause it.
- **Time limits.** An operation's `timeout_seconds` may shorten the host's limit of 30 seconds
  (`Limits.timeout_seconds`), not extend it.
- **Which records.** An operation may name a `resource`, and then the bundle needs the
  application's [entitlement settings](entitlements.md) (`--entitlements`; leave it out when no
  operation names one). The host needs token verification, to read a person's groups.
  - Run `tables-migrate --grant-batch` once, so the host can read the rows as the batch role.
  - The host does not start when it cannot read them.
- **Not there yet.** GraphQL selections
  (`selection_kinds` is left out of the bundle). The standalone command line takes no bindings, so
  such an application is embedded.

`batten.hosting.databricks.embedded` also exports `AgentOperator` and `serving_alias`. This ran on
local PostgreSQL 18 only.

## Jobs over UMF tables

Name each operation that may run as a job function with `--job-operation` when you prepare the
release. The manifest then holds `job: true` for it. A job or schedule with any other function is
refused at load, by name.

The function also needs a role that the jobs' service principal holds, as any caller does. A job's
`function` is the operation's id as declared, underscores included
([SD-045](../../02-design/solution-designs/SD-045-a-job-function-is-a-declared-operation-id.md)).

Start the run from [your own entry point](jobs.md), with the bindings the App gets, `execution`
included. The function then runs as the application's batch actor, in the same code and with the same
map of people:

- **It reaches tables only from a hook**, through `context.batch_tables()` and the commands you
  [declare there](hosting-identity.md#access-records-an-application-writes-while-it-runs). Nobody is signed in to a
  job. Its process can open no database session as a person, and the table port given to the
  execution refuses every call, whoever the code names.
- **Entitlements do not apply to it.** `job: true` and its role decide, so a function that names a
  `resource` runs without an entitlement row.
- **A retry is safe** when the hook derives each write's key from `call.key`, which is the same for the
  same run key.
- **The secrets.** Besides `BATTEN_LEDGER_KEY`, your `bindings` function must set
  `BATTEN_HOST_MATERIAL`, to the App's value. Neither may be a task parameter.
- **The login.** An installation has one runtime login, so run the jobs as the App's own service
  principal. An operator runs `tables-migrate --login ROLE --grant-batch` for it once.

## Change the tolerated lists later

`toleratedFunctions`, `toleratedGrantees` (the platform's roles) and `toleratedExtensions` say what an
installation accepts of the platform. A migration of its own changes them, and nothing else: the model
and every other setting must stay as installed.

**Change them soon after the platform grants rights on your tables to a role you have not listed.** A host
that is running goes on, but no host starts until the list names that role: a restart, a deployment or a
new instance fails with `head-view-catalog-mismatch`. A new function or extension stops only upgrades.

1. Move every host and tool that uses this database to UMF 0.10.21 first. 0.10.20 refuses a
   database with such a change in its history.
2. See what would change. Give `tables-migrate --plan` the whole new configuration in its
   `--config` file, beside `model`. Use the same model as `--previous-model` and a new
   `--migration-id`, one that no earlier migration has:

   ```json
   {"model": "application.umf.json", "configuration": {"schema": "...", "toleratedExtensions": ["vector"]}}
   ```

   It prints the plan's `digest`, the installed `head` and, under `tolerated`, the names each list
   gains and loses.
3. Build the artifact and its table binding from the installed release, as for
   [any upgrade](hosting-lakebase-operate.md#upgrade-umf-tables). `configuration.json` holds the whole new configuration, and
   `migration.json` is the file of the last install or upgrade. Give the `--migration-id` of step 2,
   here `002`. `approve-digest` must be the `digest` of step 2.

   ```sh
   batten-databricks tables-prepare BUNDLE DEPLOYMENT --configuration configuration.json \
     --previous-model application.umf.json --previous-migration migration.json --migration-id 002 \
     --prepared-migration migration-002.json --binding binding-002.json
   ```

4. Read the artifact against the database. This changes nothing:

   ```sh
   batten-databricks tables-migrate BUNDLE DEPLOYMENT --login ROLE --plan \
     --prepared-migration FILE --artifact-sha256 A
   ```

5. Apply it as any upgrade, with `--approve-digest` and `--expected-head` from step 4.
6. Restart every host. One that was running answers `unavailable` after the change.

A name can be removed only when the platform no longer has what it covered. This is tested on local
PostgreSQL 18. These commands have not run on Lakebase; a rehearsal there made the same change with UMF's own
function.
