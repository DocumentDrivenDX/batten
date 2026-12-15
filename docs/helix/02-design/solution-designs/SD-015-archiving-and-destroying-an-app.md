---
ddx:
  id: SD-015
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
    - id: CONTRACT-028
      kind: informed_by
    - id: SD-013
      kind: informed_by
---

# SD-015: Archiving an app, and destroying what the host holds for it

**Status**: Proposed. Nothing in it is built.

## 1. Why

CONTRACT-010 says that removing an app retains its persistent assets. It also says
destruction needs its own, separately scoped authorization. Destroy is not built, in
platform assets or anywhere else. A bundled app's store can be set aside and kept, but
nothing in Batten removes it.

The first consumer is UX Builder Studio. It is the host of the apps it builds, and it gives
each app a lifecycle:

- **Archive** (the owner, now or on a date). The app becomes read-only. Every change is
  refused, its data can still be read, and it can't be published. People are told when.
- **Restore** (the owner). The app is back to active, as it was.
- **Purge** (the owner, after typing the app's id). Only an archived app that nobody has used
  or changed for a set number of days can be purged. Everything then goes: the draft and
  live data (schemas, tables, audit trail), the database roles made for them, the
  definition, versions, releases, sharing, notices, secrets, schedules, inbox messages,
  usage and files. One line records that the app was purged, and by whom.
- **Delete** (the owner). An app that was never published is removed in one step, with its
  draft data.

The studio does this in its own Node code. It drops schemas and roles directly and removes
secrets from the secret store. Moving onto Batten, the host that holds those things has to
be the one that removes them.

## 2. What does not change

- Removing or stopping an app still keeps its data (CONTRACT-010, SD-013 `remove`).
  Destroying is a separate call, with its own plan and approval.
- An app can't destroy anything itself. Destroy is an operator call, never an app operation.
- Shared and external assets are never destroyed by an app's destroy. External dependents
  block it (CONTRACT-010).
- Secret values are never read or returned while they are removed.

## 3. Design

### 3.1 Read-only, as a host state

The host keeps a state for each app: `active` or `read_only`. The operator sets it
(`set_state(slug, state, reason)`), and the host records who and why.

While an app is `read_only`:

- every operation whose `mutation` is true is refused with `read_only`, before the worker
  or a hook runs;
- reads and the app's page are served;
- schedules don't fire. Each skipped firing is recorded as skipped, not missed, so
  `catch_up: latest` doesn't fire a backlog on restore;
- notifications and transfers that write are refused;
- re-admission is refused, so a new release can't be applied.

Restoring sets `active`. Nothing else changes. An archive on a date is the operator's own
timer. The host only knows the state.

### 3.2 A destroy plan

`plan_destroy(slug, scope)` changes nothing. It lists every asset the host holds for the
app, with what will happen to each:

| Asset | Destroyed as |
| --- | --- |
| The store | its database, or its schemas where several apps share a database |
| Its roles | the prefixed roles the host made for it (SD-013), named exactly |
| Storage | every object under the app's storage resources |
| Secrets | each declared purpose's value in the operator's source, through the source's own delete |
| Jobs and schedules | the declarations, pause state and run history |
| Send ledger and inbox | the app's ledger rows and any inbox messages |
| Usage records | the app's rows |
| Agent sessions | sessions the app started, through Tether's store |
| Audit | kept, unless the operator's retention says otherwise (§3.4) |

`scope` is `all` or `draft-only`. `draft-only` is for an app that never had a release. It
covers the draft's store and assets only.

The plan has a digest. It names the app's admitted digests and the store's revision. A
change to either makes it stale.

### 3.3 Applying it

`destroy(slug, plan_digest, approval, request_id)`:

- is refused unless the app is stopped (SD-013) and `read_only`, or `scope` is `draft-only`;
- takes the app's lease, so the app can't be started or re-admitted while it runs;
- removes each asset in the plan's order and records each outcome. It never stops at the
  first failure;
- returns a receipt, as CONTRACT-010's receipts do. The receipt lists what was removed, what
  was kept and why (for example, a role that still owns an object it didn't make), and the
  counts. It never lists contents or values. Its state is `done`, `partial` or `unknown`;
- is idempotent by request id. Retrying a `partial` destroy continues with what is left.

The receipt is kept after the app is gone. That is the line that says the app was destroyed,
and by whom.

The approval binds the plan digest, the operator who applied it and the person who asked.
How long an app must be idle before it may be destroyed is the consumer's own policy. The
host supplies the facts: when the app was archived, and its last use from usage records
(SD-016).

### 3.4 Audit retention

An app's audit trail is evidence, so destroy keeps it by default. The operator's retention
setting may be `keep`, `keep-for` (a number of days, after which a sweep removes it) or
`destroy`. The plan shows which one applies.

### 3.5 Platform assets

The same plan and receipt shape is CONTRACT-010's missing destroy. A provider adds
`plan_destroy` and `destroy` over a receipt's resources, with the dependents check. The
local files provider comes first. The Databricks bundle provider would run the bundle's own
destroy, after an inspection shows no dependents.

## 4. Alternatives considered

- **The consumer drops what it knows about.** This is what the studio does now. It reaches
  around Batten into the database and the secret store, and it can't see what the host made
  that it didn't (prefixed roles, ledgers, sessions).
- **Destroy on `remove`.** Simple, but it would break CONTRACT-010's rule that removal keeps
  data.
- **Archive as a role change.** Taking away every role's mutations would hide the reason and
  lose the roster to restore.

## 5. Slices

1. `read_only` on the local host. Tests: a mutation is refused before the worker; a read is
   served; a schedule doesn't fire, and doesn't catch up on restore.
2. `plan_destroy` and `destroy` for a bundled app on the local host: store, roles, storage,
   secrets (file source), ledgers and usage. Includes the receipt, `partial`, and retry.
3. Audit retention.
4. CONTRACT-010 destroy for the local files provider, then the Databricks bundle provider,
   and the Databricks secret scope.

## 6. Depends on

- SD-013 for `stop`, prefixed roles, and the operator socket that carries these calls.
- SD-016 for last use. Without it, the plan reports no last use.
- SD-017 for secrets kept per app. Without it, a secret is removed only if its purpose is
  bound to a source key used by that app alone.

## 7. Open questions

1. Should the host enforce a minimum idle time before destroy, as an operator setting, or
   leave it entirely to the consumer?
2. Should `read_only` also hide the app from the registry for people who may only use it, as
   the studio hides an archived app?
3. Should a destroy receipt be signed, like a deployment receipt?
4. Should `keep-for` audit move to a separate archive store, so the app's database can go at
   once?
