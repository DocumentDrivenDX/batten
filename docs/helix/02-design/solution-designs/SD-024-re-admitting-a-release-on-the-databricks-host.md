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

# SD-024: Re-admitting a release on the Databricks host when its tables are unchanged

**Status**: Proposed. Slice 1 is built and tested on local PostgreSQL 18. It has not run on Lakebase
(slice 3), so it is not support there.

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
- Deployments that serve UMF tables (`HostedTables`) keep `tables-migrate`, which already
  upgrades. This design is for prepared workers only.

## 3. Design

### 3.1 What is compared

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
differently is `tables_changed`, and it has no way forward until slice 2 compares the catalogs or
release migrations are built. Until then, a build that must be re-admitted keeps its UMF version.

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
construction. It also works after `stores-migrate` has moved the stores schema forward, as long
as the newer migrations are additive: an older host accepts those at start, and refuses any
other with `store migration not additive`. That check is built and is not changed here.

### 3.5 The record

A re-admission changes which authorization rules run, so it is recorded twice, in the same
transaction as the pin:

- `batten_guard.installation_history`, always;
- a row in the audit record, `release:readmitted`, when the stores binding lists `audit`. It has
  both release digests and the database user, and no person. If it cannot be written the
  re-admission does not happen. `--withdraw` writes `release:rights_withdrawn` the same way.

A deployment without the `audit` component has the history alone.

## 4. What it doesn't do

- Change tables. A release that changes tables is refused until release migrations exist. SD-014
  proposes them ([#135](https://github.com/DocumentDrivenDX/batten/pull/135), not accepted), with
  the Databricks host as its last slice. This design is the part that needs no migration, and
  SD-014 can reuse its command and history.
- Take the local host's forward-only additions (a nullable field, or a defaulted one).
- Check that two workers behave alike. As on the local host, the reviewed digest authorizes the
  incoming worker.
- Find drift made by hand in the live tables. The digest says what was installed, not what is
  there now. Slice 2 compares the catalogs.

## 5. Alternatives considered

- **Compare the live catalog** with what the new plan would install, as the local host does in a
  disposable cluster. It's stronger against drift made by hand, but needs a scratch PostgreSQL
  where the command runs, which an App or job may not have. It's slice 2.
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
2. The live-catalog comparison in `--check`, where a scratch PostgreSQL is available.
3. A workspace run on Lakebase, with a second release of a studio-built bundle. Support is
   claimed after this slice, not before.

## 7. Depends on

- The provisioning command and pin, built.
- #143's grant rule for entitlements, built.
- The text that changes when slice 1 is built: CONTRACT-015 (what a hosted store does with a new
  release), and the entitlements and hosting guides, which say a new release needs a new database.

## 8. Questions for the owner, with a recommendation for each

1. **Should the command also take the local host's forward-only additions before SD-014 lands?**
   Recommended: no. Slice 1 is an exact match, so an operator can say in one sentence what it
   does. Additions belong with the migrations that need them.
2. **Should the pin keep the previous digest for a short handover?** Recommended: no. It would let
   a release the operator replaced start again. Keep the window short instead.
3. **Should the re-admission be in the audit record as well as the history?** Recommended: yes,
   required where the stores binding lists `audit`, because the authorization rules that run have
   changed.
4. **Should taking rights away be a separate step?** Recommended: yes, for the reason in 3.4. The
   other answer is to withdraw at once and accept the outage of those reads and actions.
