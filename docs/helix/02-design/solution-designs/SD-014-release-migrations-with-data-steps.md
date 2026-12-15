---
ddx:
  id: SD-014
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-010
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: SD-006
      kind: informed_by
    - id: SD-013
      kind: informed_by
---

# SD-014: Moving a bundled app's live data to a new release, with data steps

**Status**: Proposed. Nothing in it is built.

## 1. Why

A bundled app's store can take a new build today, within narrow limits (CONTRACT-015). The
operator re-admits it with `--readmit`. The build may add a nullable field, or a required
field with a literal default. Re-admission refuses new tables and any change to fields,
types, keys or database rules. CONTRACT-010 reserves migration phases in a deployment plan,
and none is built. The plain table provider has UMF's table migrations (`plan_upgrade` and
`apply_upgrade` behind `tables-migrate`), but a bundled store has no UMF migration history.

The first consumer is UX Builder Studio. Publishing a release of an app moves the app's live
data to the new data model. The studio does that in its own Node code today. It keeps every
row:

- a new record is a new table;
- a new field is a new column, added without `NOT NULL`, so rows already there stay valid
  and an older release still on a channel keeps working;
- a removed field or record is **retired**: its column or table stays with its data, and is
  no longer required;
- a new check (allowed values, ranges, links) is added for new rows first. Then it is checked
  against the rows already there. Rows that fail are reported and kept;
- a field whose type changes to text is converted. Any other type change, and any change to a
  record's key, is refused, and nothing is applied.

A release may also declare **data steps**: changes to rows already there that the new
release needs, such as filling a new field. Each data step runs once per store, as the
person publishing. Each changed row is in the audit trail. Everything happens in one
transaction with the ledger row, so a release is applied completely or not at all.
Before publishing, the studio runs all of it and then undoes it. That shows how many rows
each data step would change, or why one can't run.

## 2. What does not change

- Startup never migrates. Applying a plan is an explicit operator call with an approved
  digest, as for `--readmit` and `tables-migrate`.
- UMF owns the meaning of the data model and its SQL. Batten makes no DDL of its own. It
  compares UMF's output for the two releases and chooses among a fixed set of forms that keep
  data.
- Batten does not interpret data steps. The app's worker runs them, as it runs actions.
- Reverting a release does not reverse data changes (CONTRACT-010).

## 3. Design

### 3.1 The plan

`plan(store, incoming)` reads the admitted release and the incoming one, and changes
nothing. It compares the incoming install plan with the store's, in the disposable cluster
that re-admission already uses. Each difference is one entry:

| Form | Applied as | Example |
| --- | --- | --- |
| `add` | as UMF wrote it | a new table, policy, grant or index |
| `add-column` | added nullable; a boolean gets a literal default | a new field |
| `retire` | kept with its data; `NOT NULL` dropped where it is not part of the key | a removed field or table |
| `check` | added `NOT VALID`, then validated; failing rows are counted, not refused | a new allowed-values list or link |
| `convert` | `USING column::text` | a field that becomes text |
| `drop` | dropped | a policy, grant or link that is gone. These hold no data |
| `refuse` | nothing | a key change, or any other type change |

A plan with any `refuse` entry can't be applied. The plan is a value with a digest, like a
`tables-migrate` plan. It names the admitted and incoming digests, the store's revision and
every entry. It never contains row values.

The plan also says whether the admitted release still fits the new schema. A plan made only
of `add`, `add-column`, `retire` and `check` keeps it valid, so release channels (SD-013,
slice 5) can keep serving it beside the new one.

Where UMF can prepare a migration for the store's profile, Batten uses UMF's instead of its
own comparison (open question 1).

### 3.2 Data steps

A release lists its data steps in its prepared inventory. Each has an `id`, a title and a
reason. The meaning is in the app's own vocabulary (for the studio, `umf.app` `dataSteps`).

After the schema changes and inside the same transaction, the host calls the incoming
worker once for each data step the store has not run. It uses a new worker entry,
`data-step`. It gets a snapshot and returns typed row changes, exactly as an action does,
with several row changes per step (SD-006). The changes are applied as the actor the
operator names (§3.4), with the action `data:<id>` in the audit trail.

The store keeps a ledger, `batten_data_steps`. Each row holds an id, the release digest, the
actor and the number of rows changed. Only the owner role can reach it. A data step whose id
is in the ledger never runs again. On a store's first admission there are no rows, so each
data step is recorded as run, having changed nothing.

The snapshot limits still apply (1,000 rows per table, 4 MiB). A data step over more rows
steps with a cursor, as SD-006 lets an action step.

A data step that the worker refuses refuses the whole release. The answer names the step and
the worker's reason.

### 3.3 Trying it first

`plan(..., try=True)` applies the whole plan and every data step, then rolls back. It
returns the plan and, for each data step, the number of rows it would change or the refusal.
It also returns, for each `check`, how many rows already there fail it. It takes the store's
write lock, so it waits for writes and writes wait for it. It has a time limit.

### 3.4 Applying

`apply(store, plan_digest, actor, request_id)` runs, in one PostgreSQL transaction:

1. the schema entries;
2. each `check` validation, each under a savepoint, so a failing one is reported and kept;
3. the pending data steps, as `actor`;
4. the ledger rows and the incoming release pin.

A digest that differs from a fresh plan is `deployment_stale`, as in CONTRACT-010. A retried
request id after a lost answer returns the first outcome.

`actor` is the person who asked for the release. The operator passes it, and the audit
records both: the operator who applied the plan and the person who asked, as CONTRACT-010
records initiating and deploying identities. With SD-013, `plan` and `apply` are calls on
the operator's socket. Without it, they are options of `batten run --readmit`.

## 4. Alternatives considered

- **Each consumer migrates its own store.** This is what the studio does now. It needs direct
  database access around Batten, and every consumer would solve it again.
- **Dropping removed fields.** Simpler, but it loses data, and it breaks an older release
  still in use on another channel.
- **Data steps as SQL in the release.** That would put author SQL in a store Batten guards.
  The worker already makes typed row changes under the app's own rules.

## 5. Slices

1. The plan with the forms in §3.1, `try` and `apply` for schema changes on a bundled store.
   Tests: each form on native PostgreSQL; a refused key change applies nothing; rows already
   there are unchanged except where a form says so.
2. Data steps: the worker entry, the ledger, the actor and audit, and `try` counts.
3. `plan` and `apply` on SD-013's operator socket.
4. The same phases for the plain table provider (`tables-migrate`) and the Databricks host.

## 6. Depends on

- SD-006, built, for several row changes in one data step.
- Re-admission on a lasting store (CONTRACT-015), built. This design widens it.
- SD-013 for slice 3 only.

## 7. Open questions

1. Should UMF prepare these migrations for bundled stores, with the keep-data forms, as it
   prepares `umf.prepared-table-migrations/2` for the table provider? Then Batten would only
   apply them.
2. Should a `check` that some existing rows fail be allowed by default, or only when the plan's
   approver accepts that count?
3. Retired columns and tables grow over time. Should the plan offer a separate, explicitly
   approved step that finally drops what no admitted release uses?
4. Is a fixed time limit for `try` enough, or should it run on a copy of the store?
