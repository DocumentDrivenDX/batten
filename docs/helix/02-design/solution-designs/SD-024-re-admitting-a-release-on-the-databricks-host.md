---
ddx:
  id: SD-024
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-006
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-024: Re-admitting a release on the Databricks host when its tables are unchanged or only added to

**Status**: Accepted. Slice 1 (unchanged tables) is built and tested on local PostgreSQL 18. It has not
run on Lakebase (slice 3), so it is not support there. Added fields (section 3.6, slice 2) are accepted
in principle and not built; section 8 lists what is still open about them.

## 1. Why

A prepared worker's database is pinned to one release. `--provision` writes the prepared
manifest's digest to `batten_guard.installation`. At start,
`HostedWorkerPostgres._check_installation` compares it with the release it serves. Any
difference refuses start ("hosted database installation pin differs"). This holds for both
profiles, `umf.app.hosted-postgres/1` and `/2`, and this design covers both.

That digest covers the whole release: the worker, the operations, the rules the worker checks,
the pages and the install plan. So any change to a records application's actions or rules needs
a fresh database, and the rows in the old one are left behind.

The local host solved this for its own stores (#39, then forward-only additions). `batten run
--readmit` admits a new release's reviewed digest on an existing store when the tables are
unchanged, and commits the new pin with any additions in one transaction. The Databricks host has
no counterpart.

The first consumer is UX Builder Studio. Its deployed copy on Databricks Apps keeps its records
on a Batten host in the same App. The studio changes its records' actions and rules often, and
its tables rarely. Each of those changes must not cost the organisation's records.

## 2. What does not change

- Start never provisions, migrates or grants. Re-admission is an operator command with the
  provisioning login, like `--provision`.
- The operator still reviews and supplies the exact digests of the release and its install plan,
  as the approved deployment documents. Nothing is admitted implicitly.
- `_check_installation` still refuses a release that is not the pinned one.
- Existing rows are never changed. A field may be added beside them, and nothing else.
- Deployments that serve UMF tables (`HostedTables`) keep `tables-migrate`, which already
  upgrades. This design is for prepared workers only.

## 3. Design

### 3.1 What is compared

Sections 3.1 to 3.5 describe slice 1, an exact match of the tables. Section 3.6 adds fields to it.

The pin gets a second column, `tables_digest`: the digest of the approved install plan's
statements, computed as the local host does (`tables_digest`). The plan holds the application's
own schema: its tables, fields, keys, row policies and grants to the guard roles.

| May change on re-admission | Is a table change |
| --- | --- |
| the worker and its operations | a table, field, type, key or default |
| rules the worker checks (authorization, validation, effects) | a row policy (a database rule) |
| pages, roles, audit slots, entitlement settings | a grant in the install plan |

Two things in the database depend on the release and are **not** in the plan. Each has a rule
of its own:

- **The receipt tables follow the profile.** A `/2` release has `issued_at` on its receipts and
  a receipt horizon table, and a `/1` release has neither. A change of profile with the same
  tables is refused as `receipts_changed`, as the local host refuses it.
- **Rights outside the plan**: the runtime login's membership of `batten_guard_batch`, which
  `grant_runtime` gives a release that declares entitlements, and the runner's rights on the
  outbox, which `link_outbox` gives a release that emits. Re-admission adds what the new release
  needs. It takes nothing away; section 3.4 says when that happens.

The digest is over the statements' text. A build with a newer UMF that words the same tables
differently is `tables_changed`, and it has no way forward until slice 2 compares the catalogs.
Until then, a build that must be re-admitted keeps its UMF version.

UMF writes a record's or a field's description as a `COMMENT ON` statement. So a reworded
description is `tables_changed` here, though the local host's `--readmit` accepts one. Slice 1
stays an exact match, and slice 2's comparison takes descriptions up.

**Entitlements.** A prepared release's entitlement record is a table in the application's schema,
and CONTRACT-035 needs its row policy to let the batch role select. Both are in the plan. So a
release that starts to declare entitlements is re-admitted only when an earlier release already
installed that record **and** that policy. Otherwise its plan has changed, and it is
`tables_changed`.

### 3.2 The command

```sh
batten-databricks readmit BUNDLE DEPLOYMENT --login ROLE [--check]
    [--installed BUNDLE DEPLOYMENT SHA256]
batten-databricks readmit BUNDLE DEPLOYMENT --login ROLE --withdraw [--check]
```

`BUNDLE DEPLOYMENT` is the **new** release and its approved documents. They are admitted as for
every operator command: `BATTEN_ENVIRONMENT_SHA256` holds the reviewed digest and
`BATTEN_POSTGRES_RESOURCE` the resource. `--login` is the App's runtime role, the value
`--provision` takes. The connection is the provisioning identity's.

It does all of this in one transaction:

1. takes the advisory lock that every write takes, so no write is in flight. The wait is
   bounded. When it runs out the answer is `busy`;
2. reads the pin, and adds the `tables_digest` column when an older Batten made the pin;
3. checks the receipt tables against the new release's profile;
4. compares `tables_digest` with the new plan's digest. If they differ it refuses;
5. adds the rights the new release needs: `grant_runtime` with its entitlement flag, and the
   outbox link when it emits;
6. writes the new pin, a row in `batten_guard.installation_history` with the old digest, the new
   one, the tables digest, the time and the database user, and the audit row (3.5).

It prints the digests as JSON, and which rights are left over from the release before.

`--check` runs the same steps and rolls back. So it finds a missing right or a missing outbox as
the real run would, and it holds the write lock as briefly.

**A pin with no tables digest.** An installation made before this change records only the
release, so the operator must also give the installed one, with `--installed BUNDLE DEPLOYMENT
SHA256`. `SHA256` is the approved digest of *its* environment document. The bundle's manifest
digest must equal the pin, and the application document that environment approves must pin the
install plan.

The command never takes the plan on trust, also not from a release whose digest is the pinned
one. The pin does not cover the plan. Preparing the same bundle's documents again compiles the
plan again, and a newer UMF may word it differently from what was installed. So the operator
keeps the approved documents of the release that made the database.

The installed deployment is not admitted as a deployment. Its host document pins the versions of
the installed packages, so after an upgrade of Batten the full admission always refuses it. The
command reads only the chain it needs: the approved environment, the application document it
pins, and the bundle and plan that document pins.

The stores schema is not touched. A release that needs a newer stores schema runs
`stores-migrate` first, as now. Seed fixtures are never loaded on re-admission.

### 3.3 Refusals

| Code | When |
| --- | --- |
| `tables_changed` | the install plan differs. With `--installed` the message lists the statements that differ. Without it only a digest of the old plan is known, and the message says so |
| `receipts_changed` | the new release has another receipt profile |
| `no_table_digest` | a pin made before this change, and `--installed` not given |
| `installed_release_differs` | the bundle given with `--installed` is not the one pinned |
| `tables_drifted` | slice 2: the plan is the installed one, and the live tables are not |
| `no_scratch_postgres` | slice 2: the disposable PostgreSQL could not start |
| `not_table_owner` | slice 2: the provisioning identity does not own a table that gets a field |
| `host_too_old` | slice 2: fields are added, and the release being served would be handed them |
| `not_admitted` | `--withdraw` with a release that is not the pinned one |
| `outbox_missing` | the release emits, and the stores schema has no messaging tables. Run `stores-migrate` first |
| `audit_unavailable` | the stores binding lists `audit` and the row could not be written |
| `not_provisioned` | the database has no pin. Use `--provision` |
| `not_prepared` | the deployment serves UMF tables. Use `tables-migrate` |
| `busy` | the write lock was not free in time |

Each refusal changes nothing. A release that is already pinned is not a refusal: the command
prints `already_admitted` and exits 0. A database that cannot be reached is reported as for every
operator command.

### 3.4 Order of a deploy

1. `readmit --check`, then `readmit`.
2. Deploy the new release to the App.
3. `readmit --withdraw`, when step 1 named rights that are left over.

Between steps 1 and 2 the old release keeps serving on the same tables, with every right it had:
re-admission only adds. That is why taking rights away is a step of its own. Were it part of step
1, an old release that declares entitlements would lose the batch role while it serves, and its
entitlement reads would fail. An old release that emits would have its actions fail.

What the window does cost:

- **The old release cannot restart in it.** The pin already names the new one. Keep the window
  short; the guide says so. The pin keeps no second digest for a handover, because that would let
  a release the operator replaced start again.
- **Rights that are left over stay until step 3.** They belong to the runtime login, which no
  caller reaches except through the release's declared operations.

`--withdraw` is new code: today `grant_runtime` and `link_outbox` only grant. It revokes the
batch role from the login when the pinned release declares no entitlements. When the release does
not emit, it revokes the runner's rights on the outbox and removes the guard schema's half of the
pairing. Staged messages stay where they are.

**Rolling back** is the same command with the old release, whose tables are the same by
construction (3.6 says what changes when fields were added). It also works after `stores-migrate`
has moved the stores schema forward, as long as the newer migrations are additive: an older host accepts those at start, and refuses any
other with `store migration not additive`. That check is built and is not changed here.

### 3.5 The record

A re-admission changes which authorization rules run, so it is recorded twice, in the same
transaction as the pin:

- `batten_guard.installation_history`, always;
- a row in the audit record, `release:readmitted`, when the stores binding lists `audit`. It has
  both release digests and the database user, and no person. If it cannot be written the
  re-admission does not happen. `--withdraw` writes `release:rights_withdrawn` the same way.

A deployment without the `audit` component has the history alone.

### 3.6 Added fields

A release whose tables differ only by added fields is re-admitted too. This is slice 2. It replaces
step 4 of section 3.2, and the rest of the command stays as it is.

**What counts as backwards compatible.** Exactly what the local host accepts (CONTRACT-015), by the same
code, so the two hosts cannot drift apart:

| Accepted, on an existing table | Refused as `tables_changed` |
| --- | --- |
| a new field that may be empty | a new table |
| a new required field with a literal default | a table or field removed or renamed |
| | a changed type, default, collation, key, constraint, index, row policy or grant |
| | a new field that is generated, an identity, of a custom type, or defaulted by an expression |

The refusal names the table and field. A new table is harmless to the old release, but the local host
refuses it too. SD-014 proposes it for both.

**How it is checked.** Against the live tables, not only the digest:

1. Before it connects to the store, the command runs the new install plan in a disposable PostgreSQL
   where the command runs, with no application data, and reads the catalog that makes. Batten already
   installs the PostgreSQL this needs. If it cannot start, the answer is `no_scratch_postgres`.
2. Under the write lock it reads the store's catalog in the same way, and compares the two.
3. It generates one `ALTER TABLE ... ADD COLUMN` for each added field, and that field's grants. It never
   runs a statement from the plan on the store.
4. It applies them, then checks that every existing row and its version mark are unchanged, that the
   store's catalog now equals the new plan's, and that the new release's snapshot still fits its limits.
5. It writes the pin, the history and the audit row as before. Any failure rolls all of it back.

`--check` prints the generated statements and rolls back. The operator reads them there: the approved
plan's digest already authorizes the tables they lead to.

The comparison also runs when the digests are equal. So a table changed by hand is found (`tables_drifted`),
and the same tables in a newer UMF's wording are accepted. A pin with no tables digest no longer needs
`--installed`, because the live tables answer the question that option was for.

**Rights.** On this host the provisioning identity made the tables and owns them, so it can add a field
without the change of ownership the local host makes. A store whose tables have another owner is
refused as `not_table_owner`.

**Waiting.** Reads do not take the write lock, and adding a field waits for the reads in progress on that
table while new ones queue behind it. That wait has a short limit of its own (2 seconds). When it runs out,
the answer is `busy` and nothing has changed.

**The old release in the window.** Its writes keep working: they name only the fields it knows, and an
added field is empty or takes its default. Its reads need one change. Today the host gives a worker each
row whole, so an old worker would be handed fields its rules know nothing about, and could return them. **The
host must give a worker only the fields its own release declares.** Batten already has that list for
each record. The change is part of slice 2, and it has to be in the Batten that serves the old release.
So the pin records whether the serving release has it, and an added field is refused as `host_too_old`
when it does not. The operator then re-admits a release with unchanged tables first, and deploys it.

**Rolling back.** The added fields stay, with their data, so the old release's plan is no longer the
store's tables. Going back is allowed on two conditions: the history names that release as pinned
before, and the live tables differ from its plan only by fields that the history records as added
since. The old release then runs as it did in the window. It does not see the added fields, and rows it
writes leave them empty or at their default. Any other release that lacks those fields is `tables_changed`.
The local host has no such way back. It asks for a backup made before the change.

For this the history row also lists the fields a re-admission added.

**How it fits with SD-014.** SD-014 ([#135](https://github.com/DocumentDrivenDX/batten/pull/135), not
accepted) covers the changes this refuses, such as new tables, retired fields and data steps, and only
on the local host. Nothing here waits for it. Its `add-column` form is this one, and its record of
retired fields could later take over the rollback rule above. If both are accepted, there is still one
command per host.

## 4. What it doesn't do

- Change tables in any way other than 3.6. The rest waits for release migrations, which SD-014
  proposes for the local host first. SD-014 can reuse this command and its history.
- Check that two workers behave alike. As on the local host, the reviewed digest authorizes the
  incoming worker.
- Find drift made by hand in the live tables, in slice 1. The digest says what was installed, not
  what is there now. Slice 2 compares the catalogs.

## 5. Alternatives considered

- **Compare the live catalog from the start.** It's stronger, and added fields need it (3.6). But it
  needs a scratch PostgreSQL where the command runs, and the exact match does not. So the exact match
  is useful alone, and comes first.
- **Trust a list of added fields in the release**, and skip the scratch PostgreSQL. The list would be
  the release's own word about its tables, unchecked against the plan the operator approved.
- **Let the old release see the added fields** in the window. It needs no change to the host, but an old
  worker could return a field that the new release's rules hide.
- **Pin only the tables digest**, and let any release with the same tables start. A release would
  then run without the operator's review of its digest.
- **A fresh database per release, copying rows across.** It needs the copy to understand every
  table, and it loses receipts and the outbox.
- **Withdraw rights during re-admission.** It is one command fewer, and an outage for the release
  that is still serving (3.4).

## 6. Slices

1. The `tables_digest` column, adopting it from an older pin, `readmit` with `--check`,
   `--installed` and `--withdraw`, the history, the audit row and the refusals, on local
   PostgreSQL 18. Tests:
   - a release that changes only an action's rule is re-admitted and keeps its rows and receipts,
     and the old release then refuses to start;
   - a changed table is `tables_changed`, and a changed profile `receipts_changed`; each leaves
     the pin as it was;
   - a release that starts to declare entitlements, on a record and policy installed before, gets
     the batch role. One that stops keeps it until `--withdraw`;
   - an older pin is adopted with the installed release given, and refused without it, also after
     an upgrade of Batten;
   - `--check` changes nothing.

   **This slice alone is not support on Lakebase**, and the guide will not say it is.
2. Added fields (3.6): the live comparison, the generated additions, the worker's rows limited to its
   own fields, and the rollback rule. Tests:
   - a field that may be empty, and a required one with a literal default, are added. Every row and its
     version mark stay, and the old release still reads and writes until it is replaced;
   - the old release is never handed an added field, in the window or after a rollback;
   - each refused form in the table of 3.6 names its table and field, and leaves the store as it was;
   - a table changed by hand is `tables_drifted`, and a long read makes the command `busy`;
   - a rollback keeps the added field's data, and going forward again finds it;
   - an older host in service is `host_too_old`;
   - both hosts give the same answer for the same pair of releases.
3. A workspace run on Lakebase, with a second release of a studio-built bundle that changes a rule and
   a third that adds a field. Support is claimed after this slice, not before.

**Slice 1 can merge alone**, and that is the proposal. It is useful by itself, because most of the first
consumer's releases change rules and not tables. Slice 2 changes no answer that slice 1 gives as a
success: it only accepts some releases that slice 1 refuses. The pin and history gain columns in the way
slice 1 already adds one.

## 7. Depends on

- The provisioning command and pin, built.
- #143's grant rule for entitlements, built.
- The local host's planning of added fields (CONTRACT-015), built. Slice 2 shares that code.
- The text that changes when slice 1 is built: CONTRACT-015 (what a hosted store does with a new
  release), and the entitlements and hosting guides, which say a new release needs a new database.

## 8. Decisions

1. **Backwards-compatible changes are taken as well as an exact match**, as the local host takes them
   (3.6).
2. **The pin keeps no previous digest for a handover.** The window is kept short instead.
3. **The re-admission is in the audit record as well as the history**, and required where the stores
   binding lists `audit`.
4. **Taking rights away is a separate step**, `--withdraw`.

Still open, with a recommendation for each:

5. **Does slice 1 merge before slice 2 is built?** Recommended: yes (section 6).
6. **Is a rollback after an added field allowed?** Recommended: yes, on the conditions in 3.6. The other
   answer is the local host's, a backup, which loses every row written since.
7. **Must the old release be kept from seeing added fields?** Recommended: yes. It costs one extra
   deploy the first time, for a store served by an older Batten.
