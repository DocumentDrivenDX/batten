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
    - id: ADR-021
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-010
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-028
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
---

# SD-015: Archiving an app, and destroying what the host holds for it

**Status**: Proposed. Nothing in it is built. Section 7 lists what the maintainers need to decide.

## 1. Why

CONTRACT-010 says that removing an app keeps its persistent assets, and that destruction needs
its own, separately scoped authorization. Destroy is not built, in platform assets or anywhere
else.

The first consumer is UX Builder Studio, the host of the apps it builds. It gives each app a
lifecycle:

- **Archive.** The app becomes read-only: changes are refused, and its data can still be read.
- **Restore.** The app is active again, as it was.
- **Purge.** An archived app that has been idle for a set time is removed with everything held
  for it. One line records that it was purged, and by whom.

The studio does this in its own code today. It drops schemas and roles directly. Once Batten
holds those things, Batten has to be what removes them.

Archive is useful alone and needs little. It is slice 1, and it depends on no other design.

## 2. What does not change

- Stopping or removing an app keeps its data (CONTRACT-010).
- An app cannot archive or destroy itself. Both are the operator's.
- Shared and external assets are never destroyed with an app. External dependents block it.
- The host only reads secrets (CONTRACT-028). This design does not change that.

## 3. Read-only (slice 1)

```text
batten run FILE --data DIR --read-only
```

The operator archives an app by stopping it and starting it with `--read-only`, and restores it by
starting it without. The flag is the whole state: nothing is written to the store, and a consumer
that archives an app keeps that fact and passes the flag. It applies to a bundle with a prepared
worker. With `--init` or `--readmit` it is refused, so an archived app takes no new release.

While an app is read-only:

| Call | Answer |
| --- | --- |
| An operation with `mutation: true`, phase `invoke` | `denied: read_only`, after the identity check and before any hook or the worker |
| The same operation, phase `observe` | Answered. A person whose last change ended `uncertain` can still learn whether it applied |
| A read, and the app's page | Served |
| A hook around a read or an `observe` | Runs (a hook runs in both phases today), but its context refuses, as `read_only`, a storage write and any request through a connection except a `GET` |

- **Nothing is in flight** when the state changes, because the host is stopped first.
- **A refusal is captured** like any other. The start itself writes one frame, `host:read_only`.
- **Schedules, notifications, agents and transfers** do not arise: a bundled app may declare only
  storage, secrets, connections and the directory (CONTRACT-015).

A host that does serve those needs more before it offers read-only: schedules that record a skipped
firing, so `catch_up: latest` runs nothing on restore; running jobs and agent turns that finish or
are cancelled first; and no uploads or sends. A Databricks host would read the state from its
approved environment. That is slice 4.

## 4. Destroy

### 4.1 The plan

`plan-destroy` changes nothing. It lists everything the host holds for the app and what will happen
to each item: `remove`, `archive`, `keep` or `blocked`.

**The list comes from the stores, not from this document.** ADR-021 makes each PostgreSQL store a
component with a public `COMPONENT`. Each component gains one more declaration: what it holds for an
application, and what a destroy does with it. A component without one fails a test, so a new store
cannot be missed. The files and roles that are not components are declared the same way by the module
that makes them.

What that covers on `main` now:

| Held by | What | In a plan |
| --- | --- | --- |
| Bundled store directory | the PostgreSQL cluster, with its roles, tables, receipts and outbox; `storage/<resource>` | remove |
| | `audit.jsonl` | archive |
| | `spans.jsonl` | remove |
| Application database | the application's schemas, action receipts and the outbox | remove |
| | roles made for it: the owner, guard and batch roles; per-person roles, including those added later (SD-033); the shared person role (SD-035) | remove, unless another database uses the role: then `blocked` |
| Stores schema: evidence | `audit`, `permissions`, `platform`, `services` | archive |
| Stores schema: state | `messaging`, `notify`, `realtime`, `vector`, `graph`, `model`, `transfers`, `settings`, and `identity` (login pins, invitations, people seen) | remove |
| Agent schema | Tether's sessions | remove, through Tether |
| Operator's files | the job store, the directories bound as storage | remove what the app's own binding names |
| Secret sources | the keys its purposes read | keep, and list the purposes for the operator |
| Platform assets | what its receipts name | keep (section 5) |

Passkey credentials and challenges (CONTRACT-037) are held in memory today. Their PostgreSQL store,
when built, is a component like the others.

**Evidence cannot be deleted row by row.** Those components have append-only tables, whose triggers
refuse a delete from every role. A stores schema goes as a whole or not at all. If it holds rows of
another application, the plan is `blocked: shared_store`.

The plan names the admitted digests, the store's revision and the archive. It has a digest. Before a
destroy starts, a change to any of them makes the plan stale.

### 4.2 Who approves

Destroying an app is a person's own decision, and an agent or a script that holds the operator's
socket or a person's token must not be able to make it. So the approval is a **person-only operation**
(CONTRACT-037), `approve-destroy`, whose inputs are the plan digest and the request id. The passkey
assertion is bound to those inputs, so it approves that plan and nothing else. Its audit row names
the person. The operator's command then presents the approval.

This has a cost to be plain about: **no shipped host wires presence yet** (CONTRACT-037, status). An
application can build its own `Host` with a verifier, but `batten run` and the Databricks host do not
read `person_only`. Destroy waits for a host that does.

Presence does not stop a person who has the machine's own account from deleting the store's
directory. It protects the path that Batten offers.

### 4.3 Applying it

`destroy(plan, approval, request_id)`, with the app stopped:

1. **Record the start** in the operator's destroy ledger, which lies outside everything the plan
   removes. If that cannot be written, nothing is touched (`audit_unavailable`).
2. **Close the store.** It is marked so that no host opens it again.
3. **Archive the evidence** (4.4) and check the copy. If that fails, nothing is removed.
4. **Remove each item** in the plan's order, recording each outcome. One failure does not stop the
   rest.
5. **Write the receipt** to the destroy ledger: `done`, `partial` or `unknown`; what was removed,
   archived and kept, and why; and counts. It never holds contents, values or names of people other
   than the approver and the operator.

**A started destroy is pinned to its plan.** Staleness is checked once, before step 1. After that the
store is closed, so nothing can be added to it, and a retry with the same `request_id` and plan
digest continues with what is left. An item that is already gone counts as removed. A retry needs no
new approval. A different plan does.

### 4.4 Audit

Evidence outlives the app, so it is copied out of the store before the store goes. The operator names
the archive, a directory on the local host, in the plan. The copy carries a digest, which the receipt
repeats. How long the archive is kept is the operator's own policy.

This design offers no way to destroy audit.

Destroy writes its own rows to the destroy ledger: `destroy:plan`, `destroy:start`, one
`destroy:item` for each item, `destroy:finish`, and a row for each refusal. The receipt and these
rows are the line that says the app was destroyed, and by whom.

### 4.5 How long an app was idle

That rule is the consumer's. The plan reports the last change in the store, and the last use where
usage records exist (SD-016, proposed). With no usage row it says `unknown`, never "not used": counts
can be lost, and old rows are swept.

## 5. Platform assets

CONTRACT-010's own destroy can use the same plan, approval and receipt, with the provider's
dependents check. It is separate work and gets its own design once section 4 is built.

## 6. Alternatives considered

- **The consumer drops what it knows about.** The studio does this now. It reaches around Batten, and
  it cannot see what the host made (roles, ledgers, sessions).
- **Destroy on `remove`.** It would break CONTRACT-010's rule that removal keeps data.
- **Archive by taking away every role's changes.** It hides the reason, and loses the roster needed
  to restore.
- **A read-only state kept in the store.** It survives a start without the flag, but the store then
  needs a way to change it while closed. The flag is enough for one app and one operator.

## 7. Questions for the maintainers

1. **May audit ever be destroyed, and where does it live when the store goes?** Recommended: not
   through this design. It is copied to an archive the operator names, outside the store.
2. **Does destroy need a present person?** Recommended: yes, for the approval, even though it must
   then wait for a host that wires presence.
3. **May the host delete secret values?** Recommended: no. The plan lists the purposes, and the
   operator removes the values.
4. **On Databricks, where does the archive go?** An App's disk does not last, and the audit table is
   in the database being removed. Recommended: a database or volume the operator names, decided with
   slice 4.
5. **Should the host enforce a minimum idle time?** Recommended: no. The consumer knows its policy,
   and the plan gives the facts.
6. **Should a read-only app be hidden from the registry?** Recommended: no. The page says what is
   available, and a consumer can hide it.
7. **Should the receipt be signed?** Recommended: yes, with the operator's key, as CONTRACT-010's
   receipts are.
8. **May a draft that only held sample data skip the present person?** Recommended: not here. Take
   it up with the design for hosting drafts (SD-013, proposed), which would have to prove that a
   store never held real data.

## 8. Slices

| Slice | What | Needs first |
| --- | --- | --- |
| 1 | `batten run --read-only` for a bundled app | acceptance of section 3 |
| 2 | Each store's declaration, its test, and `plan-destroy` for a bundled store (it removes nothing) | slice 1; questions 1 and 3 |
| 3 | `destroy` for a bundled store: approval, archive, receipt, retry | slice 2; question 2; a host that wires presence |
| 4 | Read-only and destroy on the Databricks host | slice 3; question 4; probes of role and schema removal on Lakebase |

Tests for slice 1: a change is refused before its hook and the worker run; `observe` of an earlier
change answers; a read is served; a hook around a read or an `observe` cannot write to storage or send anything but a
`GET`; `--init` and `--readmit` are refused; a start without the flag accepts changes again.

Tests for slice 3: a stale plan removes nothing; an approval for another plan is refused; a failed
archive removes nothing; a failure part way gives `partial`, and the retry finishes; a closed store
does not start; the audit copy matches its digest.
