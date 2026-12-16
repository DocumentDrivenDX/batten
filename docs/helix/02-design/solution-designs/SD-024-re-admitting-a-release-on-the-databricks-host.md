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
    - id: SD-006
      kind: informed_by
    - id: batten.databricks-remaining-work
      kind: informed_by
---

# SD-024: Re-admitting a release on the Databricks host when its tables are unchanged

**Status**: Proposed. Nothing in it is built.

## 1. Why

A prepared worker's database (profile `umf.app.hosted-postgres/2`) is pinned to one release.
`--provision` writes the prepared manifest's digest to `batten_guard.installation`. At start,
`HostedWorkerPostgres._check_installation` compares it with the release it serves. Any
difference refuses start ("hosted database installation pin differs").

That digest covers the whole release: the worker, the operations, the rules the worker checks,
the pages and the install plan. So any change to a records application's actions or rules needs
a fresh database, and the rows in the old one are left behind. The
[remaining-work record](../databricks-remaining-work.md) lists one case already: a release that
starts to declare entitlements can't be provisioned into the database of the one before it.

The local host solved this for its own stores (#39, then forward-only additions). `batten run
--readmit` admits a new release's reviewed digest on an existing store when the tables are
unchanged, and commits the new pin with any additions in one transaction. The Databricks host has
no counterpart.

The first consumer is UX Builder Studio. Its deployed copy on Databricks Apps is moving its
records onto a Batten host in the same App. The studio changes its records actions and rules
often, and its tables rarely. Each of those changes must not cost the organisation's records.

## 2. What does not change

- Start never provisions, migrates or grants. Re-admission is an operator command with the
  provisioning login, like `--provision`.
- The operator still reviews and supplies the exact digests of the release and its install plan.
  Nothing is admitted implicitly.
- `_check_installation` still refuses a release that is not the pinned one.
- Deployments that serve UMF tables (`HostedTables`) keep `tables-migrate`, which already
  upgrades. This design is for prepared workers only.

## 3. Design

### 3.1 What is compared

The pin gets a second column, `tables_digest`. It is the digest of the approved install plan's
statements, computed as the local host does (`tables_digest`). That plan holds everything the
database enforces: tables, fields, keys, row policies and grants to the guard roles. Everything
else in the release is the worker's or the host's to check, and may change freely:

| May change on re-admission | Is a table change |
| --- | --- |
| the worker and its operations | a table, field, type, key or default |
| rules the worker checks (authorization, validation, effects) | a row policy (a database rule) |
| pages, roles, audit slots, entitlement settings | a grant in the install plan |

### 3.2 The command

`batten-databricks --readmit --prepared-sha256 NEW` runs with the same environment as
`--provision`. It is also available as `--readmit --check`, a dry run. It:

1. logs in as the provisioning identity, and takes the advisory lock the hosted worker takes
   before a write, so no write is in flight;
2. reads the pin. If it has no `tables_digest` (an installation made before this change), the
   operator must also pass the installed release's bundle. The command checks that bundle's
   manifest digest equals the pin, and takes its install plan's digest as `tables_digest`;
3. compares that with the new install plan's digest. If they differ, it refuses (3.3) and
   changes nothing;
4. in one transaction, re-applies what depends on the release and not the tables:
   - `grant_runtime` with the new release's entitlement flag, revoking `batten_guard_batch` when
     the new release no longer declares entitlements;
   - the outbox link, when the new release emits on channels;
   - the new pin, and a row in `batten_guard.installation_history` with both digests and the
     time;
5. prints the digests and "tables unchanged".

The stores schema is not touched. A release that needs a newer stores schema runs
`stores-migrate` first, as now. Seed fixtures are never loaded on re-admission.

### 3.3 Refusals

| Code | When |
| --- | --- |
| `tables_changed` | the install plan differs. The message names the tables whose statements differ, and says re-admission waits for release migrations |
| `no_table_digest` | an older pin and no installed bundle given |
| `installed_release_differs` | the bundle given is not the one pinned |
| `not_prepared` | the deployment serves UMF tables; use `tables-migrate` |
| `already_admitted` | the pin is already this release. It exits 0 and changes nothing |
| `database_unreachable` | as for `--provision` |

Each refusal changes nothing.

### 3.4 Order of a deploy

1. Run `--readmit --check`, then `--readmit`.
2. Deploy the new release to the App.

Between steps 1 and 2 the old release keeps serving. That's safe because the tables are the
same, but if it restarts in that window it refuses to start. The guide says so. The old release
can't be re-admitted back unless its tables are also the same, which they are by construction, so
rolling back is the same command.

## 4. What it doesn't do

- Change tables. A release that changes tables is refused until release migrations exist. SD-014
  proposes them (open as a draft), with the Databricks host as its last slice. This design is the
  part that needs no migration, and SD-014 can reuse its command and history.
- Take the local host's forward-only additions (a nullable field, or a defaulted one). See the
  open questions.
- Check that two workers behave alike. As on the local host, the reviewed digest authorizes the
  incoming worker.

## 5. Alternatives considered

- **Compare the live catalog** with what the new plan would install, as the local host does in a
  disposable cluster. It's stronger against drift made by hand, but needs a scratch PostgreSQL
  where the command runs, which an App or job may not have. It's slice 2.
- **Pin only the tables digest**, and let any release with the same tables start. A release would
  then run without the operator's review of its digest.
- **A fresh database per release, copying rows across.** It needs the copy to understand every
  table, and it loses receipts and the outbox.

## 6. Slices

1. The `tables_digest` column, adopting it from an older pin, the command, its dry run and the
   refusals, on local PostgreSQL 18. Tests: a release that changes only an action's rule is
   re-admitted and keeps its rows and receipts; a changed table is `tables_changed` and leaves the
   pin; the old release then refuses to start; a release that starts to declare entitlements gets
   the batch grant, and one that stops loses it.
2. The live-catalog comparison in the dry run, where a scratch PostgreSQL is available.
3. A workspace run on Lakebase, with a second release of a studio-built bundle.

## 7. Depends on

- The provisioning command and pin, built.
- #143's grant rule for entitlements, built.

## 8. Open questions

1. Should the command also take the local host's forward-only additions, before SD-014 lands?
   They would run as the provisioning login, in the same transaction as the pin.
2. Should the pin keep the previous digest for a short handover, so an old instance that restarts
   during a deploy still starts?
3. Should the history row be written to the audit record as well?
