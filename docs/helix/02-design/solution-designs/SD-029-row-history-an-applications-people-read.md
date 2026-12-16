---
ddx:
  id: SD-029
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: SD-006
      kind: informed_by
    - id: SD-025
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
---

# SD-029: Row history an application's people can read

**Status**: Proposed. Nothing in it is built. It extends the prepared worker's actions (profile
`/2`, SD-006) and the audit record (`batten.postgres.audit`).

## 1. Why

The audit record (`audit_events`) keeps one row for each thing a host says about a call: the
actor, the operation, the invocation, its status, whether it changed anything, and a frame. It
doesn't say which rows a call changed, or their values before and after. It's for operators;
nothing lets an application's own people read it.

The first consumer is UX Builder Studio. An app it builds can show a **history**: who changed
what and when, with the values before and after, filtered by person, action and date. On a
screen of one row it is that row's history; elsewhere it is the history of the rows of one
record. The studio does it in its own server today:

- each row change is written, in the action's own transaction, to a per-schema `_audit` table:
  the actor, the action, the record, the row's key, insert, update or delete, and the row's
  values before and after;
- a person reads the history of a record only when the app shows it to them (a history region
  on a screen their roles may open, which the region's roles allow), and only for rows they may
  see now, by the record's row access, so the history never shows a row the access rules hide.
  A removed row is no longer seen, so its removal isn't shown either;
- at most 500 changes are read at a time, newest first.

The studio is moving its apps' records onto Batten. There an action runs in the worker's
transaction, and only the host sees which rows it changed and how.

## 2. What does not change

- An action still runs in one `SERIALIZABLE` transaction under the action lock; replay,
  `lookup` and `issued_at` work as now.
- The audit record is unchanged, and still the operator's.
- A record no history declaration names keeps no history. Profile `/1` workers are untouched.

## 3. Design

### 3.1 Declaring it

A prepared app declares, in `capabilities.json`, the records that keep a history and who may
read it:

```json
{ "history": [ { "record": "note", "roles": ["member", "lead"], "fields": ["title", "status", "owner", "day"] } ] }
```

- `record` is one of the app's tables.
- `roles` are the app's roles that may read it. A person with none of them is refused.
- `fields` are the columns kept before and after. Leave out a column that mustn't outlive its
  row (a secret, a free-text note a person may later clear); its change is still recorded, as
  changed, without its values.

The studio writes this from the app's history regions: each region's record (or its screen's
row's record), with the roles that may open the screen and see the region.

### 3.2 Writing it

In the action's transaction, for each row a declared record's effect inserts, updates or
removes, the worker writes one row to `batten_guard.row_history`:

| Column | What |
|---|---|
| `application`, `seq` | the application, and its order |
| `at` | the transaction's time |
| `actor` | the subject the host resolved (never a value the page sent) |
| `operation`, `invocation` | the action and its call, as in `audit_events` |
| `record`, `row_key` | the row |
| `change` | `insert`, `update` or `delete` |
| `before`, `after` | the declared fields, as JSON; absent on insert and delete respectively |

The table is append-only to every role but the schema owner, as `audit_events` is. A run that is
rolled back writes nothing. An undo (SD-025) writes its own rows, as `undo`.

### 3.3 Reading it

A host-provided read, `history`, with `{record, key?, limit?}`:

1. Refuse `history_not_declared` if the record keeps no history, and `forbidden` if the actor
   has none of its roles.
2. Read the newest rows for the record (and key), at most `limit` (default 50, at most 500).
3. Keep only rows whose `row_key` the actor may read now, by the same row-access predicate the
   snapshot uses for that record, evaluated in the same transaction.
4. Answer `{at, actor (the subject's display name and address), operation, record, key, change,
   before, after}`, newest first.

On the Databricks host the read is answered by the same worker, as the forwarded person. An
application's own server (SD-023) may read it as its companion, for the people it serves.

### 3.4 Keeping it

Rows are kept for the operator's horizon (`--history-retention-days`, default 400) and pruned by
the same operator command that prunes receipts. Removing an application removes its rows.

## 4. Refusals

| Code | When |
|---|---|
| `history_not_declared` | the record keeps no history |
| `forbidden` | the actor has none of the declaration's roles |
| `invalid_request` | a limit outside 1–500, or a key for a record with no such column |

## 5. Tests

- An insert, an update and a delete each write one row, with the declared fields only, and a
  rolled-back run writes none.
- A person reads only rows they may see now; a removed row's history is not read.
- A role the declaration doesn't name is refused; an undeclared record is refused.
- The same suite on the local host and on Lakebase.

## 6. What the studio does meanwhile

The studio keeps writing `_audit` in its own schemas and answers history from its server, with
the rules above (`apps/studio/server/api.ts`, `packages/app-definition/src/history.mjs`). Its
apps on Batten's hosts show "This app's host keeps no history of changes yet" until this is
built.
