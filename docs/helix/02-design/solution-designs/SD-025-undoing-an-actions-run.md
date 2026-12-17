---
ddx:
  id: SD-025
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
---

# SD-025: Undoing an action's run

**Status**: Proposed. Nothing in it is built. It extends the action receipts of profile `/2`
(SD-006).

## 1. Why

A prepared worker's action runs in one transaction and leaves a receipt in
`batten_guard.receipts`. The receipt is keyed by the caller's key and `issued_at`, and holds the
outcome, the number of effects and the staged messages. It's enough to replay or look up a run.
It isn't enough to take one back: it doesn't say which rows the run changed, or how they were
before.

The first consumer is UX Builder Studio. The people using an app it builds get **Undo** on the
confirmation of an action, for ten minutes. That covers adding, changing and removing rows, in
one step or many, bringing a file in, and an AI step filling fields. The studio does it in its
own server today:

- a recording store notes each row's before-image on first touch, and its after-image once the
  run commits;
- undo checks every row still equals its after-image, and refuses `UNDO_STALE` if not. It then
  restores the rows newest first, in one transaction, as the same person, audited as `undo`. A
  row with no before-image is removed, one with no after-image is inserted, and the rest are
  updated;
- a run that sent messages or called another service offers no undo;
- an undo is kept per app, data (draft or live), person and release, and used once.

The studio is moving its records and its apps' records onto Batten, including its deployed copy
on Databricks Apps, where they run on a Batten host in the same App. There, the action runs in
the worker's transaction, and only the host can see what it changed.

## 2. What does not change

- An action still runs in one `SERIALIZABLE` transaction under the action lock, and replay,
  `lookup` and `issued_at` work as now.
- A receipt is still written for every applied or rejected run, and pruned at the retention
  horizon.
- Profile `/1` workers are untouched.

## 3. Design

### 3.1 Declaring it

A release opts in with `undo` in `capabilities.json`:

```json
"undo": {"operations": "*", "window_seconds": 600}
```

- `operations` is `"*"` or a list of operation ids.
- `window_seconds` is at most the operator's ceiling, `BATTEN_UNDO_SECONDS` (default 600, at
  most 3,600).

The Databricks host admits it beside `audit`, `entitlements` and `resources`.

### 3.2 What the receipt keeps

When an undoable operation applies, the worker's transaction also records a **change set** on
its receipt:

- each row it touched, once, in the order first touched: table, key, `before` (or null) and
  `after` (or null), each as the database keeps it (`to_jsonb` of the row);
- the release's table digest (SD-024's `tables_digest`, or the local pin's);
- `undo_until`, the commit time plus the window.

Rows whose before and after are equal are left out. No change set is kept when:

- the run staged a message (SD-006's outbox), or a hook used any capability that reaches
  outside the database (egress, notify, model, browser, storage writes, jobs). The call's scope
  already records each use;
- the run was stepped (`on_limit: step`), since its work spans calls;
- it touched more than 256 rows, or the change set exceeds 1 MiB;
- the actor is a batch actor.

The outcome says whether undo is available, with `undo: {until}` or `undo: null`. The handle is
the run's own key. There's no separate token, because only the run's own subject may use it.

### 3.3 The undo operation

`undo` is a reserved operation name, like `snapshot`. A call carries its own key and `issued_at`
and `inputs: {receipt: <key of the run>}`. In one transaction under the action lock, the host:

1. finds the receipt and its change set. It must be the caller's subject, within `undo_until`,
   with the same table digest, and not already undone. Otherwise it's `undo_unavailable`;
2. checks that the caller may still call the original operation now, with current roles and
   entitlements (CONTRACT-035). Otherwise it's `permission_denied`;
3. checks every row still equals its `after`, or is still absent. Otherwise it's `undo_stale`;
4. restores the rows newest first: delete where `before` is null, insert `before` where `after`
   is null, otherwise update to `before`. A constraint the restore breaks (say someone has since
   taken a unique value) rolls everything back as `undo_stale`;
5. applies the usual write limits, marks the run's receipt `undone_by: <undo key>`, and writes
   the undo's own receipt, which can be replayed like any other.

The undo runs as the runner role, under the same row policies as the run. Provisioning grants
the runner the inverse privileges (insert where an undoable action deletes, delete where it
inserts) only on the tables of undoable operations. An undo stages no messages and is not itself
undoable.

### 3.4 Keeping and removing

A change set holds copies of application rows, including rows the run deleted. So it lives only
for its window: a sweep sets it to null once `undo_until` has passed. The receipt itself stays
until the retention horizon, as now. Re-admission that changes tables, and SD-014's migrations,
clear every change set. SD-015's destroy removes them with the receipts.

### 3.5 Refusals and audit

| Code | When |
| --- | --- |
| `undo_unavailable` | no change set: not undoable, not found, another subject's, past its window, already undone, or the tables changed |
| `undo_stale` | a row changed since the run, or the restore breaks a constraint |
| `permission_denied` | the caller may no longer call the original operation |

Another subject's receipt gets `undo_unavailable`, so nobody learns that a key exists. The audit
records action `undo` with the original operation, the hash of its key, the number of rows and
the outcome. It never records row values.

## 4. What it doesn't do

- Take back a message, a call to another service, or anything else outside the database.
- Undo someone else's run, such as an administrator undoing a person's change.
- Keep a history, redo, or undo past the window.
- Undo a job's run, or a stepped run.

## 5. Alternatives considered

- **Each application keeps its own history table.** Every application would redo it, and its row
  rules would have to hide each entry from everyone but its author.
- **Compensating actions the application declares**, one inverse per action. Selector effects
  and AI-filled fields have no clean inverse, and a wrong inverse silently corrupts data.
- **Audit triggers on every table.** They keep history forever, cost every write, and still need
  the same staleness check.
- **A token kept in the host's memory**, as the studio does now. It's lost on restart, and with
  several instances only one of them knows it.

## 6. Slices

1. Change sets in receipts and the `undo` operation on the local bundled host. Tests: an undone
   create, change and delete leave the rows as before; a row changed by someone else is
   `undo_stale` and nothing changes; another person, a second undo and an expired window are
   `undo_unavailable`; a run that staged a message keeps no change set; no row value appears in
   audit.
2. The Databricks hosted worker, the inverse grants at provisioning, and the sweep.
3. Hooks: a run through a hook is undoable only when its scope recorded no outward capability
   use.

## 7. Open questions

1. Should the staleness check also compare the row version (`xmin`), so a same-value write by
   someone else also counts as a change?
2. Should UMF's action protocol name undo, so the worker itself can declare an action not
   undoable?
3. Should a person with a declared role be able to undo another person's run within the window?
