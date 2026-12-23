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
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-010
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: SD-006
      kind: informed_by
    - id: SD-028
      kind: informed_by
---

# SD-014: Moving a bundled store's rows to a new release, with data steps

**Status**: Proposed. Nothing in it is built. Section 7 lists what the maintainers decide; until then
every choice here is a recommendation.

## 1. Why

A bundled app's store takes a new build today within narrow limits (CONTRACT-015). `--readmit` accepts an
added field that is nullable, or required with a literal default. It refuses new tables and any change to
existing fields, types, keys or database rules. The plain table provider has UMF's table migrations
(`tables-migrate`), but a bundled store has no UMF migration history.

The first consumer is UX Builder Studio. When a release of an app changes the data model, the studio moves
the app's rows in its own Node code today, and keeps every row:

- a new record is a new table, and a new field is a new column;
- a removed field or record is **retired**: it stays, with its data;
- a new check applies to new writes, and existing rows that fail it are reported and kept;
- a field may become text. Any other type change, and any change to a key, is refused.

A release may also declare **data steps**: changes to existing rows that it needs, such as filling a new
field. Each runs once per store. All of it happens in one transaction, and can be tried first.

**What this covers.** The bundled store on the local host, with the host stopped. The Databricks host is
left out. [#256](https://github.com/DocumentDrivenDX/batten/pull/256) (SD-024, proposed) adds re-admission
there for unchanged tables. Changed tables there need a design of their own after it, which can reuse the
plan and data steps here.

## 2. What does not change

- Start never migrates. Applying a plan is an explicit operator call with an approved digest.
- What `--readmit` accepts today it still accepts, in the same way. That includes a required field with a
  literal default, added as `NOT NULL`.
- UMF owns the meaning of the data model. Batten writes no DDL from the model. It chooses among the fixed
  forms of 3.1, as re-admission does today for an added field.
- Batten does not interpret data steps. The release's worker runs them, as it runs actions.
- Reverting a release does not reverse data changes (CONTRACT-010).

## 3. Design

### 3.1 The plan

```sh
batten run FILE --readmit --plan   [--as ACTOR] ...
batten run FILE --readmit --approve-digest SHA256 --request-id ID [--as ACTOR] ...
```

The other options are `--readmit`'s own: the reviewed manifest digest, and the install plan with its
digest. A plain `--readmit` keeps today's limits.

**The host is stopped for both commands.** Like `--readmit` today, they take the store's exclusive lock
without waiting, and refuse a store that is open.

`--plan` compares the store's catalog with the one the incoming install plan makes in a disposable
cluster, as re-admission does today. Each difference is one entry:

| Form | Applied as | Example |
| --- | --- | --- |
| `add` | as UMF wrote it | a new table or index |
| `add-column` | as today if it is nullable or has a literal default. Otherwise nullable, and recorded as such (3.2) | a new field |
| `retire` | kept with its data; `NOT NULL` dropped | a removed field or table |
| `restore` | nothing; the retired column or table is in use again, **with its old values** | a removed field that comes back with the same type |
| `check` | added `NOT VALID`, then validated after the data steps | a new allowed-values list or link |
| `drop-check` | dropped | a check or link that is gone |
| `convert` | `USING column::text`. It rewrites the table's rows and **cannot be undone** | a field that becomes text |
| `access` | as UMF wrote it, or dropped | an added, removed or changed row policy or grant |
| `refuse` | nothing | a key change; any other type change; a new unique rule that existing rows break; a retired name reused with another type; a `convert` that an index, check or policy depends on |

A plan with any `refuse` entry cannot be applied.

`access` entries change who can read what, so they are listed apart from the rest. Today re-admission
refuses them all.

**`--plan` also tries it.** It applies everything, data steps included, then rolls back, within a time
limit. It prints the entries, the number of rows each data step changes, and the number of rows that fail
each `check`. It never prints row values.

The plan's digest covers the admitted and incoming release digests, the store's recorded catalog, the
actor, every entry, the data steps to run and the count of failing rows for each `check`. So a
different count needs a new approval.

### 3.2 A store that no longer matches one release

Today re-admission ends by requiring the store's catalog to equal the incoming one. After a `retire` it
never will again. A record in the guard schema replaces that check. It holds:

- the store's whole catalog, as it was when the last plan committed;
- each **departure** from the admitted release: a retired column or table, a required column kept
  nullable, and a check that is not validated.

Three rules follow:

1. **Before a plan**, the live catalog must equal the recorded one. Any other difference is drift, and the
   answer is `store_drifted`. A store with no record yet is taken as it is, as today.
2. **After applying**, the catalog must equal the incoming release's plus the recorded departures.
   Anything else rolls back.
3. **A departure stays until a later plan ends it.** A required column stays nullable in the database for
   as long as this design is all there is. The worker requires it on every write. A check becomes valid
   when a later plan finds no failing row.

A row that fails a `NOT VALID` check is kept, but PostgreSQL applies the check to every later write to that
row. A person editing another field of it is refused until the row is put right. The plan says so beside
the count.

Existing rows are still proven unchanged, down to their version marks, in every table with no `convert`
entry and no row changed by a data step.

### 3.3 Data steps

A release lists its data steps in its prepared inventory, each with an `id`, a title and **the roles that
may run it**. The ones the store has not run go in the order the release lists them.

**The call.** The host calls the incoming worker once per step, through a new entry, `data-step`. The
worker gets a snapshot and returns typed row changes, as an action does (SD-006). A step stages no
messages. It has no cursor: re-admission refuses a table over 1,000 rows, so a step always sees them all.

**The gate.** A data step is an operation, `data:<id>`, in the release's grant map (CONTRACT-035 rule 7).

- A step with no roles is refused, like any other operation without a grant.
- `--as` names the actor. It must be one of the incoming release's actors and hold one of the step's
  roles. It is required when there are steps to run.
- No route serves `data:<id>`. Only the re-admission command can run it.
- It names no resource, so entitlements have nothing to decide. No hook runs around it, and a hook named
  for one refuses the release.

**Who it runs as.** Locally, the named actor, recorded beside the operator. The operator vouches for that
name; no credential of the person is involved. That is only sound where identities are fixtures. The
Databricks rule is question 5.

**Once per store.** A ledger in the guard schema holds each step's id, release digest, actor and number of
rows changed. A step in the ledger never runs again. On `--init` every step is recorded as run, with no
rows changed.

A step the worker refuses refuses the whole release. The answer names the step and the worker's reason.

### 3.4 Applying

One PostgreSQL transaction:

1. makes the plan again and compares digests. A difference is `deployment_stale`;
2. applies the schema entries, with checks `NOT VALID`;
3. runs the pending data steps. A row a step writes must pass the new checks;
4. validates each check under a savepoint. One that fails is kept as `NOT VALID`;
5. checks the catalog, the rows and the snapshot limits, as in 3.2 and as today;
6. writes the ledger rows, the catalog record, the request id with its outcome, and the release pin.

A request id used again returns the first outcome, and with another plan it is refused.

### 3.5 The audit

Frames hold counts and ids, never row contents (CONTRACT-001). The rows a step changed are not in the
audit; the ledger has only their number.

| Frame | When |
| --- | --- |
| `release:migrate` | `started` before the transaction, and how it ended after it: operator, both digests, plan digest |
| `data:<id>` | the same pair for each step: actor, operator, rows changed |
| `release:plan` | the same pair for a plan. It ran release code on real rows, so it is recorded, as one that changed nothing |

If `started` cannot be written, nothing runs (`audit_unavailable`). If the ending cannot be written after a
commit, the answer is `uncertain`, and the same request id then gives the outcome from the store. These are
the rules every capability call follows.

## 4. Alternatives considered

- **Each consumer migrates its own store.** It needs direct database access around Batten, and every
  consumer would solve it again.
- **Dropping removed fields.** Simpler, and it loses data.
- **Data steps as SQL in the release.** That puts the author's SQL in a store Batten guards.
- **Refusing a check that existing rows fail.** One old row would block a release, with no way to put it
  right first.

## 5. Slices

All on native PostgreSQL, with the host stopped.

1. `--plan` and `--approve-digest` with `add`, `add-column`, `retire`, `restore`, `drop-check` and
   `access`, and the catalog record. Tests: each form; a refused key change applies nothing; a hand-made
   change is `store_drifted`; a retired name with another type is refused; a stale digest applies nothing.
2. `check` and `convert`. Tests: failing rows are counted and kept; a changed count needs a new approval;
   `convert` keeps every value as text.
3. Data steps. Tests: a step runs once; an actor without the role, and a step without roles, are refused;
   a refused step leaves the store as it was; no frame holds a row value; no audit, no change.

## 6. Depends on

- Re-admission on a lasting store (CONTRACT-015) and several row changes in one action (SD-006), built.
- A new worker entry, so the compilers that make workers must add it before slice 3.

Contract text that changes when it is built: CONTRACT-015, where re-admission "refuses new tables" and the
way back is to "restore a pre-upgrade backup" (still true after a `convert`); CONTRACT-010, which should name this
as a first use of the migration phase it requires to be planned and authorized; and CONTRACT-035 rule 7,
which should name `data:<id>`.

## 7. Questions for the maintainers, with a recommendation for each

1. **Should UMF prepare these migrations, so Batten only applies them?** Recommended: yes, as the target.
   Build slice 1 in Batten now, behind the same plan, and switch when UMF provides it. The meaning of the
   data model then stays in one place.
2. **May a new check go in when existing rows fail it?** Recommended: yes, when the approver has seen the
   count. The digest covers it.
3. **Should retired columns and tables ever be dropped?** Recommended: not in this design. It can be a
   later step with its own approval.
4. **Is a time limit enough for trying a plan, or should it use a copy of the store?** Recommended: a time limit.
   The host is stopped and a table holds at most 1,000 rows.
5. **Who does a data step run as?** Recommended: locally, a named actor of the release, recorded beside the
   operator. On the Databricks host, the operator's identity, with the person who asked recorded as
   attribution only, until a person's credential can be carried (SD-028 section 4.1). Never a silent
   stand-in for the person.
6. **Does a data step pass the access gate?** Recommended: yes, as in 3.3.
7. **Is the local store worth building first?** If published apps run on Databricks (SD-013, proposed in
   [#134](https://github.com/DocumentDrivenDX/batten/pull/134)), their rows are there and not here.
   Recommended: yes, if the Databricks design is expected to follow. The plan, the catalog record and the
   data steps are the same in both, and are cheaper to prove here. If it is not, leave this proposed.
