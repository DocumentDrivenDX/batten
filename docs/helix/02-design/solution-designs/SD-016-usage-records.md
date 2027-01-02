---
ddx:
  id: SD-016
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-021
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-036
      kind: informed_by
    - id: CONTRACT-039
      kind: informed_by
    - id: SD-028
      kind: informed_by
---

# SD-016: Usage records

**Status**: Proposed. Nothing in it is built. Section 6 lists what the maintainers need to decide.

## 1. Why

Batten's audit trail says what each operation did, who asked and how it ended. It is evidence. It
does not answer a plainer question: how many people use this app, and how much?

The first consumer is UX Builder Studio, the host of the apps it builds. It shows people in the last
7 and 30 days, activity per day, how many people are on each release, and when the app was last
used. For an app's owner it lists the people. It counts these at its own proxy today, which goes away
once Batten serves the apps.

Reading this out of audit would mean scanning evidence that is meant to be written once and read
rarely, and each consumer would define a visit again.

**Out of scope: cost and tokens.** This record cannot say what an app or an engagement costs. Token
counts are in the audit frames of model and agent calls (CONTRACT-024, CONTRACT-033), where an
operator's function can attach an engagement. A cost report belongs there.

## 2. What does not change

- Audit is unchanged. Usage records are not evidence, and may lose a count.
- No operation waits for usage, or fails because usage cannot be written.
- Batten keeps no copy of a directory (CONTRACT-036). Usage holds ids, never names.

## 3. Design

### 3.1 What is counted

Counting is off until the operator turns it on. The host then keeps one row for each application,
person, release and UTC day:

| Field | Counted when |
| --- | --- |
| `visits` | a person's first admitted call after a gap (30 minutes by default, set by the operator) |
| `changes` | an operation with `mutation: true` ends `succeeded` |
| `assisted` | the same, when the call came through an agent or MCP (`via` is `tether` or `mcp`). It is not also in `changes` |
| `last_at` | any of these |

- **A visit is a call, not a page load.** The route that serves an app's page does not know who asked
  (`batten.asgi`, `index`), and on the local host the page loads before anyone signs in. An app's page
  reads as soon as it opens, so the first call is the visit. A script that calls with a person's
  session is counted too.
- **A call through an agent or MCP is not a visit.** It has a person behind it, so it counts under
  that person, in `assisted`.
- **Not counted at all:** refused and failed calls, `observe`, jobs (their actor is not a person), an
  application's own server, and events on a followed stream.
- **Two instances may count one visit twice**, since each keeps the gap in memory.
- **A preview** is run with counting off, so building is never mixed with using.

`release` is the admitted release's id and digest.

Counts are gathered in memory and written every few seconds as upserts that add. A failed write is
tried once more, then dropped, and an operator-visible counter says how many were lost.

### 3.2 Who a person is

A row holds the person's id and nothing else about them. Where the host has a permanent id
(`workspace-user:<id>`, `invited:<32 hex>`; CONTRACT-001), that is the id kept. Otherwise it is the
actor's subject, which on Databricks is `user:<email>`: there, the record does hold an address. The
operator's guide has to say so.

**Batten returns no names.** Whoever reads the list looks the ids up in the directory as themselves,
with their own token (SD-028, section 4.1), and sees only the people they could already see. An id the
directory does not show them stays an id.

### 3.3 Who may read it

**The operator** reads any app's counts with a command on the store.

**An app** reads its own through a hook. It declares what it needs, one grant for each kind of read,
as the directory does (SD-028, section 6.1):

```json
"usage": {"read": ["summary", "people"]}
```

| Declared | Permission key | Risk | Returns |
| --- | --- | --- | --- |
| `summary` | `usage/read/summary` | routine | people in 7 and 30 days, visits and changes per day and release, last use. No ids |
| `people` | `usage/read/people` | data | per person: id, last use, visits, changes, release |

- **Deny by default.** An undeclared read is `not_declared`. The operator approves each key in the
  permission ledger (CONTRACT-027), which is asked again at each call.
- **People need a second yes.** The operator's binding has `detail: none | subjects`, and the default
  is `none`, which refuses `people`. This also covers the local host, where no ledger may be bound.
- The operation's own roles decide who reaches the hook.

`last_use` with no rows is `unknown`. It never means "not used": counts can be dropped and old rows
are swept.

### 3.4 Audit

Counting writes no audit rows. These do, and each is a required row: if it cannot be written, nothing
is returned or removed (`audit_unavailable`).

| Row | When |
| --- | --- |
| `usage:read:people` | an app or the operator reads people. It says how many, never who |
| `usage:read:summary` | an app reads a summary |
| `usage:forget` | the operator removes a person's rows. It says how many rows, not whose |
| `usage:sweep` | old rows are removed, with the count and the cut-off day |

A refused read writes its row with the code.

### 3.5 Keeping and removing

Rows are kept for 400 days by default. The operator can set fewer. The sweep runs at start and daily.
`forget_subject(id)` removes every row of one person, invited people included, and drops their counts
still in memory. The next use starts a new row; to stop that, the person has to lose access.

### 3.6 Where it lives

| Host | Store |
| --- | --- |
| Local | SQLite, in the app's data directory |
| Databricks | a `usage` component in the stores schema (ADR-021), listed in the stores binding |

An app's rows go when its store is destroyed (SD-015, proposed).

## 4. Alternatives considered

- **Count from audit.** It is evidence, not a fast read, and its retention is not this record's.
- **Each app counts its own use.** Every app would need a hook on every operation.
- **Store a name with each id.** It would keep a copy of the directory, and show an owner people the
  directory might not show them.
- **Count page loads.** The page route has no identity (3.1), and reloads would inflate it.

## 5. Slices

| Slice | What | Needs first |
| --- | --- | --- |
| 1 | Counting for one bundled app on the local host, in SQLite; the operator's read, `forget_subject` and the sweep, with their audit rows | acceptance of this design |
| 2 | The app's read from Python hooks, then in the TypeScript table | slice 1; an accepted contract with its own number, and the public names; questions 1 and 5 |
| 3 | The PostgreSQL component and the Databricks host | slice 2 |

No slice needs SD-013 (one host for many apps) or SD-015 (destroy). If a host serves several apps, each
row already names its application.

Tests for slice 1: a call after the gap is a visit and one within it is not; a refused, failed or
observed call counts nothing; an MCP call counts as `assisted` and not as a visit; a failed write
leaves the call's outcome alone and raises the counter; a sweep, a removal or a read of people that
cannot be audited does nothing; an invited person's rows can be removed.

## 6. Questions for the maintainers

1. **May an app's owner see who used it?** Recommended: ids only, off by default, and names only
   through the directory as the reader.
2. **Do cost and tokens belong here?** Recommended: no (section 1).
3. **What is a visit?** Recommended: a person's first call after a gap, since the page route has no
   identity.
4. **How do agents, MCP, jobs and streams count?** Recommended: agent and MCP changes under the
   person, apart from their own; jobs and streams not at all.
5. **Is 400 days right?** Recommended: yes, as the default. It covers a year-on-year comparison, and
   the operator can shorten it.
6. **Should a preview be counted separately, or not at all?** Recommended: not at all.
7. **UTC days, or a time zone the operator sets?** Recommended: UTC. A stored day cannot be moved to
   another zone later.
8. **Should reads be counted?** Recommended: no. A page's own reads would swamp the number.
