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
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: CONTRACT-036
      kind: informed_by
---

# SD-029: Row capture, and a row history an application's people can read

**Status**: Proposed. Nothing in it is built. It extends the prepared worker's actions (profile
`/2`, SD-006).

It has two parts. Section 3 is the **capture**: the host notes what each action did to each row.
Section 4 is the first use of it, a **history** that people read. Undo (SD-025, proposed in
[#158](https://github.com/DocumentDrivenDX/batten/pull/158)) is the second, and depends on section 3.

## 1. Why

The audit record (`audit_events`) says that a call happened, who made it and how it ended. It does
not say which rows changed, or their values. It is for operators, and an application's own people
cannot read it.

The first consumer is UX Builder Studio. An app it builds can show who changed what and when, with
the values before and after, for one row or for a record. The studio does this in its own server
today. It is moving its apps' records onto Batten, where the action runs in the host's transaction
and only the host sees every change.

## 2. What is true today

- **The host writes the rows, not the worker.** The worker returns effects; the host builds each
  statement from the prepared declaration and runs it (`umf_postgres/local/_rowwrite.py`, `_sets.py`
  and `AppWorkerPostgres._apply`). So the capture is host code in `batten.umf_postgres`.
- **The host has no per-person row rule for a prepared release.** It sends the worker every row, and
  the release's own code decides what the person sees. Only the worker can say whether a person may
  see a row. Section 4.3 follows from this.
- **PostgreSQL 18, which the profile requires, returns both images from the write itself**
  (`RETURNING to_jsonb(old), to_jsonb(new), new.xmin`). Checked on 18.7. The capture needs no extra
  read, and works for selector effects, whose rows nobody knows in advance.
- **A prepared store is small.** The worker's message holds at most 1,000 rows of each table and
  4 MiB in all, and a write that would pass either is rolled back.

## 3. The capture

For each row an action changes, the host has: the record, the key, `before` (absent on insert),
`after` (absent on delete) and the row version (`xmin`) it left. A row changed twice in one run counts
once, with its first `before` and last `after`. A row that ends as it began is dropped.

Each use keeps only what it needs, in a table of its own:

| | History (this design) | Undo (SD-025) |
| --- | --- | --- |
| Keeps | the declared `fields`, before and after | the declared record's whole `before`, and the row version; no `after` |
| Who reads it | the roles the declaration names, for rows they may see | nobody. The host uses it, and no call returns it |
| How long | the operator's horizon, 400 days by default | the undo window, at most an hour |

- **Same transaction.** Both are written inside the action's savepoint. A rejected or failed run
  leaves nothing. If the write fails, the action fails.
- **Off by default.** With neither declared, no `RETURNING` is added and nothing is kept.
- **Only what the host wrote is seen.** A cascading foreign key or a trigger would change rows without
  the host's statement. Admission refuses a release that asks for history or undo on a record one of
  them can change (`capture_incomplete`).
- **Profile `/1` workers are untouched.**

## 4. The history

### 4.1 Declaring it

In `capabilities.json`:

```json
{ "history": [ { "record": "note", "roles": ["member", "lead"],
                 "fields": ["title", "status", "day"],
                 "visible": "note-visible", "visible_fields": ["owner"] } ] }
```

- `record` is one of the release's records. A record that is not named keeps no history.
- `roles` may read it. The host's gate treats this as the grant of the `history` operation, so an
  empty list allows nobody (CONTRACT-035 rule 7).
- `fields` are kept and shown. Everyone in `roles` sees all of them, so a field that only some of
  them may see must be left out. A change to a field that is not listed is recorded by the field's
  name, without values.
- `visible` names a read in the worker that decides which rows the person may see (4.3).
- `visible_fields` are kept only for that decision, and are never returned.

### 4.2 Writing it

One row per changed row in `batten_guard.row_history`:

| Column | What |
|---|---|
| `seq`, `at` | its order, and the transaction's time |
| `actor` | the subject the host resolved, never a value the page sent |
| `operation`, `invocation` | the action and its call, as in `audit_events` |
| `record`, `row_key`, `change` | the row, and `insert`, `update` or `delete` |
| `before`, `after` | the declared `fields` |
| `changed` | the names of the fields that changed |
| `access` | on a delete, the `visible_fields` of the row's last image |

The runner role may insert and select, not update or delete. An undo writes its own rows, with the
operation `undo`. An entry over 64 KiB keeps the names of its changed fields and drops the values.

### 4.3 Reading it

`history` is a reserved operation, like `snapshot`: `{record, key?, limit?, cursor?}`.

1. The gate checks the role. A record with no declaration is `history_not_declared`.
2. The host reads up to `limit` entries, newest first (default 50, at most 500).
3. It asks the release's `visible` read, as the person, in the same read-only transaction, which rows
   they may see:
   - a row that **exists** is judged as it is now;
   - a row that was **deleted** is judged on its last image, from `fields` and `visible_fields`.
4. Entries for rows that are not allowed are left out. A failed or malformed answer refuses the whole
   call. It never means "allowed".
5. The answer is `{at, actor, operation, record, key, change, changed, before, after}` for each entry,
   and `next`, a cursor for older ones.

**Deletes stay visible** under this rule: whoever could see the row when it was deleted, judged by
today's rules, sees who deleted it. If the rule depends on another row that is also gone (a note in a
deleted project), the release should answer "not visible".

**Paging.** The cursor is a position in `seq`, for the same record and key. A page can be short or
empty and still have a `next`, because entries are left out after they are read. That shows that
something older exists, and nothing about it.

### 4.4 Naming people

The host never returns the stored subject, because on Databricks it can hold an email address.
`actor` is `{self, display_name}`:

- `self` is true for the reader's own changes;
- `display_name` comes from the directory (`batten.directory`), **asked as the reader**, at read time.
  It is null when the release declares no directory, the directory shows the reader nobody, or the
  call's directory budget is spent (10 lookups a call).

Locally the in-memory provider answers, since a person's directory id is their subject. On
Databricks no directory provider is built, so a reader would see only `self` until one is. That provider
also needs to find a person from a subject, which the port has no call for.

### 4.5 Keeping and removing it

- **Horizon.** `--history-retention-days`, 400 by default. A read never returns an entry past it. The
  command that prunes receipts also deletes them, with the schema owner's login. Nothing schedules
  that command today, so the operator must.
- **On request.** An operator command, with the same login, removes the values of one row's history,
  or of one field across a record (`--record`, `--key` or `--field`). The entries stay, with `at`,
  `operation` and `change`, and say that their values were removed. It covers undo's images too, and
  is audited with counts and never values. This is the remedy when an author kept a field they
  should have left out.
- Removing an application removes its history.

## 5. Refusals and audit

| Code | When |
|---|---|
| `history_not_declared` | the record keeps no history |
| `forbidden` | the actor has none of the declaration's roles |
| `history_unavailable` | the `visible` read failed or gave a malformed answer |
| `invalid` | a limit outside 1 to 500, or a cursor for other arguments |

A read is audited like any other, with the record and the number of entries, never a key or a value.

## 6. What it does not do

- Record reads, or changes made outside an action (an operator's SQL, a migration).
- Replace the audit record, or serve as evidence against the schema's owner.
- Filter by person or date in the host. The page filters what it was given (question 4).

## 7. Alternatives considered

- **A history table the application declares and its actions write.** It works today, in the same
  transaction, with nothing new in Batten, and suits an action that changes one known row. It fails
  for the rest: a selector effect ("close every open task") does not tell the worker which rows it
  changed; the table counts toward the 1,000 rows and 4 MiB a prepared store may hold, so a busy app
  would start refusing writes; and an author who forgets one action has a silent gap.
- **Triggers on each table.** They see every change, including an operator's. But they are code in the
  schema that neither UMF nor the approved plan describes, and they do not know the actor or the
  operation unless the host tells them.
- **The audit record, with values added.** Its frames never carry row contents (CONTRACT-001), and it
  is the operator's.
- **One table for history and undo.** Undo needs whole rows for minutes; history needs a few fields for
  a year. One table would keep whole rows for a year, or make history unreadable.

## 8. Slices

1. **The capture**, on the local host, with no reader. Tests: insert, update, delete and a selector
   effect give the right images; a row changed twice is one entry; a rolled-back run leaves none; a
   cascading key is refused at admission.
2. **History** on the local host: declaring, writing, `history`, the cursor and names. Tests: a person
   sees only rows `visible` allows, a deleted row included; `visible_fields` and subjects are never
   returned; a failing `visible` refuses; entries past the horizon are not returned.
3. **Keeping and removing**: the horizon in the prune command, and removal on request.
4. **The Databricks host.** An installed store needs the new tables added with the owner's login, which
   is a change of tables under SD-024 and not yet designed.

SD-025's slices follow slice 1.

## 9. Open questions

1. **Is row history a Batten host feature or a UMF one?** Recommended: Batten captures, because only
   the host sees the rows, and the declaration moves to UMF if UMF grows one. The table and the
   capture would not change. Ask UMF before slice 2 fixes the shape of the declaration.
2. **Is the rule for deleted rows right?** Recommended: yes, the last image under today's rules. Hiding
   deletes leaves the first question people ask unanswered.
3. **Is 400 days the right default?** Recommended: yes, as an operator setting. An app with personal
   data should set less.
4. **Should the host filter by person, operation or date?** Recommended: not at first. Add it when a
   page has to read many pages of history to fill one screen.
5. **May an application remove history itself, through an operation?** Recommended: no. Removal stays with
   the operator, so that nobody can change a row and then erase the trace.
6. **May an application's own server read history as its companion (SD-023, proposed
   in [#168](https://github.com/DocumentDrivenDX/batten/pull/168))?** Recommended: not in these
   slices. A companion is not a person, so `visible` has nobody to answer for.
