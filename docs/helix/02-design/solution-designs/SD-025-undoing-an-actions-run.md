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
    - id: CONTRACT-037
      kind: informed_by
    - id: CONTRACT-039
      kind: informed_by
---

# SD-025: Undoing an action's run

**Status**: Proposed. Nothing in it is built. It extends the action receipts of profile `/2`
(SD-006), and depends on the row capture in SD-029, section 3 (proposed in
[#172](https://github.com/DocumentDrivenDX/batten/pull/172)).

## 1. Why

An action's receipt (`batten_guard.receipts`) says what a run returned. It does not say which rows
the run changed, so nothing can take the run back.

The first consumer is UX Builder Studio. The people using an app it builds get **Undo** on an
action's confirmation for ten minutes, for any action that changed only the app's own rows. The
studio does this in its own server today. It is moving its apps' records onto Batten, where only the
host sees what an action changed.

## 2. What does not change

- An action still runs in one `SERIALIZABLE` transaction under the action lock. Replay, `lookup` and
  `issued_at` work as now.
- A receipt is still written for every applied or rejected run, and carries no row values.
- Profile `/1` workers are untouched.

## 3. Design

### 3.1 Declaring it

A release opts in, in `capabilities.json`:

```json
"undo": {"operations": ["add-note", "close-tasks"], "window_seconds": 600}
```

`operations` is a list, or `"*"` for every action. `window_seconds` is at most the operator's ceiling,
`BATTEN_UNDO_SECONDS` (600 by default, at most 3,600).

### 3.2 What a run keeps

When an undoable action applies, the host keeps the capture's images in a table of their own,
`batten_guard.undo_images`, in the same transaction: for each changed row, its record and key, `before`
(absent when the run inserted it) and the row version (`xmin`) the run left (absent when it deleted
the row). It does not keep `after`; the row version stands for it. The run's subject, its operation, the
tables digest and the end of the window are kept once.

Nothing is kept, and the outcome says `undo: null`, when the run:

- staged a message;
- was stepped (`on_limit: step`), since its work spans calls;
- changed more than 256 rows, or its images pass 1 MiB;
- was a batch or service actor's;
- belongs to an operation with a hook (see slice 3).

Otherwise the outcome says `undo: {until}`. The handle is the run's own key.

**Who can read an image.** Nobody. Images hold whole rows, including fields the caller may not see,
because a restore must put those back too. No operation, receipt, replay, log or audit frame returns
one, and `undo` answers with a count. They can be read only with the host's database roles and by the
operator, who can read the tables themselves.

### 3.3 The undo operation

`undo` is a reserved operation, like `snapshot`. It has its own key and `issued_at`, and the inputs
`{receipt: <key of the run>}`. In one transaction under the action lock, the host:

1. finds the run. It must be the caller's, inside its window, with the same tables digest, and not
   already undone. Otherwise `undo_unavailable`;
2. checks that the caller may still call the original operation, with today's roles and entitlements
   (CONTRACT-035). Otherwise `permission_denied`;
3. restores the rows, newest first, each with **one checked statement**:
   - an inserted row: `DELETE ... WHERE key = ? AND xmin = ?`;
   - a changed row: `UPDATE ... SET <declared fields> WHERE key = ? AND xmin = ?`;
   - a deleted row: `INSERT` of `before`, which fails if the key is taken.

   A statement that does not change exactly one row, or breaks a constraint, rolls everything back as
   `undo_stale`;
4. applies the usual size limits, records the run as undone and writes the undo's own receipt.

An undo stages no messages, runs no hook and cannot be undone. "Undone" is a row in a table keyed by
the run, not a change to its receipt: the runner role may only insert and select receipts.

**Why the row version.** Any later write changes it, even one that puts back the same values, and that
is still someone else's change. It costs one thing: after runs A and B change the same row, undoing B
writes the row again, so A can no longer be undone.

### 3.4 Privileges

No new privilege on application tables is needed. The runner role of a `/2` worker already holds
`INSERT`, `UPDATE` and `DELETE` on every table in `app_data` (`AppWorkerPostgres._grant_mutations`). What
bounds a write is the host, which builds each statement from the declaration, and here also from an
image it wrote itself. A caller names only a run. So an undo can put back what one run of theirs changed, and
nothing else. The runner needs insert, select and delete on the two new tables.

### 3.5 Person-only operations, agents and tools

- **Person-only operations** (CONTRACT-037). `undo` refuses a run of one with `person_only`. A second
  reserved operation, `undo-in-person`, takes the same inputs and is itself person-only, so the host's
  gate asks for a passkey assertion bound to that receipt before anything runs. Two names are needed
  because the gate reads the flag from the operation, before the run is looked up. No shipped host reads
  `person_only` or mounts the presence routes yet, so until one does, such a run is not undoable.
- **Agents and MCP.** Neither an agent's tools nor an MCP catalog may name `undo` or `undo-in-person`.
  Admission refuses them, as it refuses a person-only operation today, and `undo` refuses a delegated
  actor. The person can still undo, from the page, what an agent did for them.
- **What this does not stop.** On the Databricks host, a program holding the person's own token looks
  like the person. It could call `undo`, and take back that person's recent runs, except person-only
  ones. It could already call every other operation the person can.

### 3.6 Keeping and removing

The window is checked on every undo, so an expired image is never used. The host deletes expired images in
each action's transaction and when it starts. An app that nobody uses keeps its last ones until then, or
until the operator's prune command. Re-admission that changes tables, a restore from a backup and the
removal of a row's history on request (SD-029, section 4.5) clear them too.

### 3.7 Refusals and audit

| Code | When |
| --- | --- |
| `undo_unavailable` | not undoable, not found, another person's, past its window, already undone, or the tables changed |
| `undo_stale` | a row changed since, or the restore breaks a constraint |
| `permission_denied` | the caller may no longer call the original operation |
| `person_only` | the run was of a person-only operation, or the caller is delegated |

Another person's run gives `undo_unavailable`, so nobody learns that a key exists. The audit records the
original operation, the hash of its key, the number of rows and the outcome, never values.

## 4. What it does not do

- Take back a message, a call to another service, or anything outside the database.
- Undo another person's run, a job's run or a stepped run.
- Redo, or undo past the window. History is SD-029.

## 5. Alternatives considered

- **Compensating actions the application declares.** Selector effects and fields an AI step filled have no
  clean inverse, and a wrong one silently corrupts data.
- **Undo from the history table.** History keeps only declared fields, so it cannot restore a row, and it
  is off for most records.
- **Restore as the schema owner.** The runtime login cannot act as the owner, and should not start to.
- **Each application keeps its own images.** Every app would redo it, and they would count toward the
  1,000 rows and 4 MiB a prepared store may hold.

## 6. Slices

SD-029's slice 1 (the capture) comes first.

1. **`undo` on the local host.** Tests: undoing a create, a change, a delete and a selector effect leaves
   the rows as they were, unlisted fields included; a later write, even with the same values, is
   `undo_stale` and changes nothing; another person, a second undo and an expired window are
   `undo_unavailable`; a revoked role is `permission_denied`; a tool or catalog naming `undo` is refused;
   no image appears in an outcome, receipt, log or audit frame.
2. **The Databricks host.** An installed store needs the new tables added with the owner's login. SD-024
   covers only unchanged tables, so this waits for that step to be designed.
3. **Operations with a hook.** A hook can call another service after the action has committed, so the host
   must decide when the hook ends, and drop the images if it reached outside the database.
4. **`undo-in-person`**, once a host serves presence.

## 7. Open questions

1. **Is undo a Batten host feature or a UMF one?** Recommended: Batten's, since it needs the host's view of
   the rows. Ask UMF whether its action protocol should let an action declare itself not undoable; the
   release's `operations` list does that until then.
2. **Compare the row version, or the values?** Recommended: the row version. It is stricter and keeps fewer
   copies of rows. The cost is in section 3.3.
3. **May a role undo another person's run?** Recommended: no. It needs its own rules for who, and for telling
   the person.
4. **Is the bearer-token limit in section 3.5 acceptable?** Recommended: yes. It gives a token holder nothing
   beyond the person's own recent changes, and person-only acts are excluded.
