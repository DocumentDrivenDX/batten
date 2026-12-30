---
ddx:
  id: SD-006
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-007
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-030
      kind: informed_by
    - id: ADR-011
      kind: informed_by
---

# SD-006: Multi-row actions and transactional messages

**Status**: design, with a first slice built in PR 36. "Scope" below says once what is built, what ran
on Databricks and what is not; do not describe anything outside it as supported. Where the shipped
code differs from sections 3 to 8, the code and the UMF contracts govern (the departures are listed
in Scope).

**The worker is gone.** The prepared Node worker this design was written for is removed
([SD-037](SD-037-python-only-backend-with-a-locked-module-set.md),
[SD-050](SD-050-an-app-engine-in-the-hosts-process.md)). What it decides is kept and runs in Batten's
Python: several row changes and staged messages in one transaction under one receipt, in the shapes of
section 3. The reply now comes from an app engine in the host's process. Read "the worker" below as that
engine, `AppWorkerPostgres` as `AppPostgres` with `AppEnginePostgres`, `HostedWorkerPostgres` as
`HostedEnginePostgres`, and the two `/2` profiles as the one format `umf.app.postgres/1`; the one-change
`/1` profiles no longer exist.

**The question** (from a Studio app author): "Studio apps lean on actions that change several
rows at once (submit a week and lock its entries, merge entries, message everyone whose week is
short). The bundle worker returns one row change. Could a host apply several, plus the messages
sent, in one transaction?"

**Answer**: yes. The host already runs an action in one `SERIALIZABLE` transaction that holds the
guard decision, the write and the receipt. Two limits stand in the way: the host accepts at most one
effect, and the messaging store cannot join that transaction. This note proposes a bounded, ordered
list of row changes plus a bounded list of messages, all applied in the same transaction under one
receipt, and the messaging-store entry point that lets the host write publish intents (an outbox) in
that transaction.

## Governing spec: Batten implements UMF as written

The UMF author's direction is that Batten implements directly against UMF's action specification and
does not define a parallel vocabulary. The governing documents are `umf.actions` (CONTRACT-900) and
its first executable profile `umf.actions.tx/1` (CONTRACT-901, with `rules/1`, `keys/1`, `roles/1`) in
`DocumentDrivenDX/umf`; `bulk/1` (CONTRACT-904) is the separate answer for very large sets. Where
this note and UMF differ, UMF is right and this note is corrected. UMF has since defined
`tx/2` (CONTRACT-911: `issued_at`, a retention horizon, recorded rejections, `lookup`), `sets/1`
(CONTRACT-912: bounded selector effects, optional stepping) and `emit/1` (CONTRACT-913), which
answer the proposals Batten filed in umf#198. Batten implements them as written; section 11 is
the record of how they were proposed, not a dependency.

What the spec already gives, which Batten implements and does not invent:

| UMF (CONTRACT-900/901) | Batten implementation |
| --- | --- |
| An action is one store transaction: guard decision, an ordered recipe of effects (`create`, `set`, `delete`, `link`, `unlink`) across up to 128 frames and 256 effects, verification, receipt and "any outbox fact" commit together | `AppWorkerPostgres._write`: lift the "at most one effect, one row each" rule to the spec's bounds (section 3) |
| Caller key, replay, `lookup`, `indeterminate`, `Committed {changes, receipt, verification}` | The existing `batten_guard.receipts` row, extended to hold the whole committed result (3.6) |
| Frames freeze selected identities; effects must stay inside them | The host builds every statement from the prepared declaration, never from worker text, and checks each effect's record and fields against it. It does not evaluate UMF frames or authorize per effect: that rests on the trusted worker, which the operator pinned by digest |
| Preconditions with named rejections; postconditions fail with full rollback | Worker refusal and deterministic rejections commit a recorded receipt (3.6a); postcondition failure rolls back |
| `atomicity: single-store`; cross-store effects refuse | The same-database proof for messages (4.3) |
| An outbox fact commits with the changes; typed events are a separate integration contract | Messages (section 4), a Batten host obligation until UMF defines an event effect |

What is Batten's own, because it is a host concern and not UMF's: identity and the permission
ledger, guard-role grants, the messaging store and its limits, and the mapping of UMF statuses to
`OperationOutcome`.

### Scope: what is built and what is not

This is the one statement of scope; the rest of the note is the design behind it.

**Built in slice 1** (PR 36, not yet merged), on the local prepared-app host
(`umf.app.local-postgres/2`) and the Databricks hosted worker (`umf.app.hosted-postgres/2`):

- several key-addressed effects (`insert`, `update`, `delete`, one row each) in one `SERIALIZABLE`
  transaction with one receipt (CONTRACT-911);
- bounded selector effects (CONTRACT-912): `set`, `delete` and `assert` by `where`, with `limit`
  and `expect`, and optional stepping (`on_limit: step`, a call `cursor`, a receipt `step` of
  `{matched, more, last}`);
- `issued_at` on the call, a retention horizon (`receipt_expired`), recorded rejections committed as
  receipts (3.6a), and `lookup` (the `observe` phase) that returns the receipt or `not_found`;
- messages (CONTRACT-913) staged in the action's transaction with deterministic ids, and the
  permission kind `messaging/stage/<resource>` checked before the first effect **on the Databricks
  host only**: the local host has no permission ledger, its stage gate is unset and an unset gate
  passes, so locally a revoked stage grant does not stop staging;
- the outbox: the stores-schema store on the Databricks host, and on the local host its own outbox
  (`batten_messaging`) read by a library consumer (`OutboxConsumer`, at least once).

- receipt pruning: `AppWorkerPostgres.prune(dsn)`, which on a hosted store runs with the schema
  owner's login through `batten-databricks receipts-prune` (the runtime login cannot delete
  receipts). Nothing schedules it.

**What ran on Databricks** (one statement; every other mention in this note refers to it): the
hosted worker ran on a PostgreSQL 18 Lakebase Autoscaling project (stores migration, outbox link,
multi-row apply with a message, lookup, rejection, step, stage gate, concurrent writers) and as a
Databricks App on `ashlar-dev` (invoke, replay, lookup, `not_found`, a recorded rejection and its
replay, a staged message, and a revoked stage grant giving `permission_revoked`). The job
`--issued-at` format was not exercised. This is not a qualification.

Where the code departs from the text below, UMF's contract and the code govern and this note is
corrected. The departures: UMF's wire names for the effect kinds (`channel`, `id`, `payload`; a
receipt lists `{channel, message_id}`; a failure detail is `{phase, index, effect}`, not
`{kind, index}`); a one-day default retention (`retention_ms` in the prepared command); the binding
gaining `issued_at` and `cursor`; message ids that hash `issued_at`; the failure mapping in 2d; and
a different `prepared.json` shape than 6.2 draws: top-level `channels` (`{name: {resource, mode,
subscriptions, profile}}`), `max_messages_per_action`, `max_bytes_per_action`, `retention_ms` and
`future_skew_ms` instead of an `actions` map with `maxEffects` and per-action `messages`. Code
names are free functions on a `StageTarget` (`stage_sync`, `lock_resources_sync`,
`StageIssuer(target)`), not methods on a store (4.2).

**Not built:** operator redrive of dead messages, topology reconciliation, a host-owned consumer
loop (the consumer is a library a handler drives), scheduled receipt pruning, windowed message
rate limits, `PostgresMessageStore` as the local host's messaging capability (the local consumer
does build one over its own outbox), a stage permission check on the local host, a hosted-store
`step` and job-date run beyond the statement above, `bulk/1`, a Fireweed executor, and Databricks
qualification. Sections 10 and 11 are prior art and history, not requirements.

## 1. What the code does today (verified)

| Fact | Where |
| --- | --- |
| One action is one connection, `SERIALIZABLE`, `statement_timeout 20s`, `SET LOCAL ROLE batten_guard_runner`, and a transaction-level advisory lock (170086) serializing every write. | `app_worker.py` `_execute_app` |
| Guard decision, writes and the receipt row (`batten_guard.receipts`: key, binding, result) commit together. A repeat of the same key with the same binding returns the stored outcome (`recovered`); a different binding is `invocation_conflict`. | `_write` |
| The worker (`worker.mjs`, from the UMF compiler) is a child process with an empty environment, 20 s timeout, 4 MiB in and out. It reads a snapshot of every table, at most 1000 rows each (`_rows`), and replies `{"outcome": {...}, "effects": [...]}`. | `_evaluate`, `_rows` |
| **Limit 1**: `len(effects) == int(outcome["ok"] is True)`, so a success has exactly one effect and a refusal has none. | `_write` |
| **Limit 2**: each effect must change exactly one row (`insert`, `update` by key, `delete` by key); `update` cannot change the key. | `_apply`, `_write_row` |
| Any `ValueError`, worker or driver failure on a write is reported as `uncertain` / `provider_unconfirmed`, even when the transaction certainly rolled back. | `_execute_app` |
| `HostedWorkerPostgres` (Databricks) reuses the same `_write`; it only changes identity, clock and the connection source. | `hosted_worker.py` |
| Messaging: `Channel.stage` raises `unsupported`; `Store` has `publish`/`lookup` only. CONTRACT-007 already defines `TransactionContext`, `StagedPublication` and the `transactional_publish` feature, and says the feature MUST be refused until an exact bridge exists. | `_client.py`, CONTRACT-007 "Transaction participation" |
| `PostgresMessageStore.publish` inserts the message, locks the resource row, checks pending bytes and inserts one delivery per subscription, in one async transaction on its own connection. | `postgres/messaging/_store.py` |
| The permission gate names each messaging call `messaging:<operation>:<resource>` and checks the ledger before the store call. | `messaging/_client.py` `call` |

The advisory lock in the first row changes in the design: it is taken before the transaction
begins (4.2), so the snapshot is never taken while waiting for it.

The host owns the action's connection. That is the "exact bridge" CONTRACT-007 lacks: the executor
can issue a `TransactionContext` for a connection it opened and verified, and the messaging store
can write on it.

## 2. Diagrams

### 2a. One action, commit and rollback paths

```mermaid
sequenceDiagram
  autonumber
  actor B as Browser
  participant H as Host
  participant W as Worker (node)
  participant L as Permission ledger
  participant P as PostgreSQL (one transaction)
  B->>H: invoke(operation, inputs, key)
  H->>P: advisory lock (autocommit connection, bounded wait), then BEGIN SERIALIZABLE, SET ROLE guard, search_path
  H->>P: SELECT receipt WHERE key
  alt receipt exists, same binding
    P-->>H: stored result (outcome, effects, message ids)
    H-->>B: recovered result, nothing re-applied
  else no receipt
    H->>P: read snapshot rows
    H->>W: stdin: identity, operation, inputs, records
    W-->>H: outcome, effects[ ], messages[ ]
    H->>H: validate shape and limits, derive message ids
    alt worker refused cleanly (ok=false, no effects, no messages)
      H->>P: INSERT refusal receipt, COMMIT
      H-->>B: denied or business code (recorded)
    else validation fails or ok=false carries effects/messages
      H->>P: ROLLBACK
      H-->>B: unavailable (effects_rejected), no receipt
    else ok=true
      H->>L: Databricks host only: check messaging/stage/RESOURCE for each distinct resource
      alt permission denied, revoked, expired, or ledger unavailable
        H->>P: ROLLBACK
        H-->>B: denied or unavailable, no receipt
      else permitted
        loop effects in order
          H->>P: INSERT / UPDATE / DELETE / ASSERT
        end
        H->>P: lock distinct message resources in sorted order
        loop messages in order
          H->>P: stage: message + deliveries into outbox tables
        end
        H->>P: SET CONSTRAINTS ALL IMMEDIATE, INSERT receipt
        alt any statement fails
          H->>P: recorded rejection: ROLLBACK TO savepoint, INSERT rejection receipt, COMMIT. Error: ROLLBACK
          H-->>B: precondition_failed incl. MESSAGE_LIMIT (recorded) or unavailable (not recorded), no effect visible
        else COMMIT succeeds
          P-->>H: committed
          H-->>B: succeeded (applied)
        else COMMIT outcome unknown
          H-->>B: uncertain, retry with the same key
        end
      end
    end
  end
```

### 2b. The worker reply, before and after

```mermaid
flowchart LR
  subgraph Before["Today: batten.bundle/2, profile umf.app.local-postgres/1"]
    direction TB
    R1["{ outcome: {ok: true, ...},<br/>effects: [ ONE row change ] }"]
    R1 --> A1["host: len(effects) == 1<br/>one row changed<br/>receipt = outcome"]
  end
  subgraph After["Proposed: profile umf.app.local-postgres/2"]
    direction TB
    R2["{ outcome: {ok: true, ...},<br/>effects: [ e1, e2, ... eN ]   (ordered, N &lt;= max_effects)<br/>messages: [ m1, ... mM ]   (M &lt;= max_messages) }"]
    R2 --> A2["host: validate whole reply first<br/>apply e1..eN in order, stage m1..mM<br/>receipt = outcome + counts + message ids"]
  end
  Before ==> After
```

### 2c. What is inside the transaction and what is not

```mermaid
flowchart TB
  subgraph TX["One PostgreSQL transaction (atomic: all or nothing)"]
    direction LR
    D["app_data rows<br/>insert / update / delete"]
    R["batten_guard.receipts<br/>outcome, counts, message ids"]
    O["Outbox: messaging_messages<br/>+ messaging_deliveries (ready)"]
  end
  subgraph OUT["Outside the transaction (not atomic with it)"]
    direction TB
    C["Consumers receive and handle<br/>after commit, at least once"]
    K["Acknowledge / retry / reject<br/>(settle) own transactions"]
    N["Notifications: a consumer sends later<br/>through notify, deduplicated by key"]
    X["Anything outside the database<br/>(email, webhook, broker)"]
  end
  TX -- "visible only after COMMIT" --> C
  C --> K
  C --> N
  N --> X
```

### 2d. Failure cases and outcomes

| Case | Detected | Result for the caller | Database state |
| --- | --- | --- | --- |
| Worker refuses (`ok:false`) but the reply still carries effects or messages | host, shape check | `unavailable` / `effects_rejected` | rolled back; no receipt |
| Worker refuses cleanly (`ok:false`, no effects, no messages) | host | `precondition_failed` or `denied` with the worker's business code (unchanged) | committed with refusal receipt (0 effects, 0 messages), as today |
| Reply malformed, over a limit, repeats a row, names an undeclared record, field or resource | host, before any SQL | `unavailable` / `effects_rejected` (reason class in audit, not in the reply) | rolled back |
| Snapshot table exceeds 1000-row cap before worker runs | host, `_rows` | `unavailable` / `effects_rejected` (a data-size cap the worker cannot fix; not recorded) | rolled back |
| Messaging resource not granted, revoked, expired (Databricks host; the local host has no ledger and the gate passes) | permission gate | `denied` / `permission_denied` (or `permission_revoked`, `permission_expired`) | rolled back; no effects applied |
| Permission ledger unreachable at use | permission gate | `unavailable` / `ledger_unavailable` (fail closed) | rolled back; no effects applied |
| A message limit in the 3.5 table (count, bytes, one payload, header count or bytes) | host, in `stage_all`, after the effects ran | `precondition_failed` / `MESSAGE_LIMIT` | rolled back to the savepoint; rejection receipt committed (recorded) |
| Resource `max_pending_bytes` exceeded on stage (the store's `limit_exceeded`) | store | `unavailable` / `backpressure` (transient queue pressure; retry later with the same key; the store's code never reaches the caller) | rolled back; no receipt |
| A key effect hits a missing row (0 rows; key effects carry no `expect`) | host | `unavailable` / `effects_rejected` (a worker bug under the lock; not recorded) | whole action rolled back |
| A selector effect's row count is outside its `expect`, or its `where` matches more than `limit` | host | `precondition_failed` / `expect_unmet` or `limit_exceeded`, with the failing index | rolled back to the savepoint; rejection receipt committed (recorded) |
| `CHECK`, `NOT NULL`, or data-type violation on an effect | PostgreSQL | `unavailable` / `effects_rejected` (worker emitted invalid column values), with the failing index | whole action rolled back |
| Foreign key or unique violation on any effect | PostgreSQL | `precondition_failed` / `FOREIGN_KEY` or `DUPLICATE_KEY` (unchanged codes), with the failing index (none for a deferred constraint, found at the final check; 3.3) | rolled back to the savepoint; rejection receipt committed (recorded) |
| Serialization failure, deadlock, or the bounded wait for the action lock | PostgreSQL | `unavailable` / `backpressure`; safe to retry with the same key | rolled back |
| Same message id with different content (`id_conflict`), a topology change under the action (`binding_changed`), or an invalid or poisoned transaction context (`transaction_invalid`) | store, in `stage_all` | `unavailable` / `effects_rejected` (a host or worker fault, not the caller's; the code never reaches the caller) | whole action rolled back; no receipt |
| Failure before COMMIT was sent (any of the above) | host | status chosen as above, never `uncertain` | rolled back |
| Failure or lost connection during COMMIT | host | `uncertain` / `provider_unconfirmed`; retry with the same key | unknown: either all committed or none |
| Retry after a committed action | receipt | `succeeded`, `status: recovered`, same message ids | unchanged |
| Same key, different identity, operation or inputs | receipt | `invalid` / `invocation_conflict` (unchanged) | unchanged |
| `observe` phase, receipt present | receipt | `recovered` result, including message ids | unchanged |
| `observe` phase (lookup), no receipt | receipt | `/2`: `not_found` (HTTP 404) for a key inside retention; a key older than the horizon is `receipt_expired`; `/1`: `uncertain` / `outcome_not_observed` (unchanged). The action never runs in `observe`. | unchanged |
| `observe` phase, same key but another `issued_at` or caller | receipt | `invalid` / `invocation_conflict` | unchanged |
| Messaging store is not in the application's database (for example SQLite) | host, at admission | action declaring messages is refused at startup (`unsupported`), never at runtime | none |

A reply is accepted whole or not at all. The reply of a refusal must be `{"outcome": {"ok": false, "code": ...}, "effects": [], "messages": []}`; anything
else is a worker contract violation (the first row).

## 3. Part 1: several row changes in one action

### 3.1 Worker reply

`worker.mjs` replies with one JSON document on stdout. Proposed reply for profile
`umf.app.local-postgres/2` (the full JSON Schema is in section 6):

```json
{
  "outcome": { "ok": true, "week": "2026-W14", "locked": 5, "reminders": 2 },
  "effects": [
    { "record": "week",  "kind": "update", "key": "w-2026-14-ana",
      "values": { "state": "submitted" } },
    { "record": "entry", "kind": "update", "key": "e-101", "values": { "locked": true } },
    { "record": "entry", "kind": "delete", "key": "e-102" },
    { "record": "entry", "kind": "insert",
      "values": { "id": "e-103", "week": "w-2026-14-ana", "hours": 8 } }
  ],
  "messages": [
    { "resource": "timesheet-events",
      "payload": { "profile": "review-json-v1", "value": { "type": "week.submitted", "week": "w-2026-14-ana" } },
      "headers": { "type": "week.submitted" } }
  ]
}
```

A refusal stays `{"outcome": {"ok": false, "code": "WEEK_LOCKED"}, "effects": [], "messages": []}`.
A zero-effect, zero-message success (`{"outcome": {"ok": true, ...}, "effects": [], "messages": []}`)
is valid (for example `remind_short_weeks` when zero weeks are short) and records a receipt.
`effects` entries keep today's shape and meaning (`record`, `kind`, `key` for update and delete,
`values` for insert and update); single-column primary keys remain the v1 boundary of
`AppWorkerPostgres`. A reply without `messages` means none, so a profile `/1` worker
reply (zero or one effect) is a valid profile `/2` reply. The `snapshot` read operation refuses any
non-empty `messages` just as it refuses non-empty `effects`. `outcome` MUST NOT carry the
host-reserved top-level keys `status`, `messages`, or `failed`. Compatibility is carried by the
prepared format ID, not by sniffing the reply: an older host that does not know `/2` refuses the
bundle at admission rather than failing an action at run time.

### 3.2 Per-effect rules

*Built (see Scope): key-addressed `insert`, `update` and `delete`, each exactly one row, and the selector effects of CONTRACT-912. UMF's wire names for the effect kinds govern; `insert`/`update` are this note's table vocabulary.*

| Kind | Required fields | Rows changed | Notes |
| --- | --- | --- | --- |
| `insert` | `record`, `values` (all non-null columns without defaults) | exactly 1 | Primary key is in `values`. |
| `update` | `record`, `values`, and `key` or `where` | `key`: exactly 1; `where`: bounded by `expect` | `values` may not contain the key. Column set must be a subset of the record's fields. |
| `delete` | `record`, and `key` or `where` | `key`: exactly 1; `where`: bounded by `expect` | |
| `assert` | `record`, `expect`, and `key` or `where` | none (reads) | Checks a precondition with no write. Failing it rejects the action. |

**Addressing.** `key` names one row. `where` is a typed predicate tree over declared fields
(`eq`, `ne`, `lt`, `lte`, `gt`, `gte`, `in`, combined with `and`, `or` and `not`; at most 64 nodes,
depth 8 and 64 `in` values), never SQL text, so every statement stays host-built from validated identifiers
and bound values. A `where` effect MUST carry
`expect: {"min": m, "max": n}`, MUST include an access term, an `eq` or `in` on the record's key or an indexed field, either as the whole `where` or inside its top-level `and` (an `or`, a `ne` or an unindexed equality would scan the table under the lock; the prepared declaration lists the indexed fields); ranges may narrow an access term but cannot stand alone, and may carry `limit` (default 1000, ceiling 1000); the host locks at
most `limit + 1` matching rows, rejects with `limit_exceeded` if more match, and rejects with
`expect_unmet` if the count is outside `expect`. A `key` effect changes exactly one row and carries no
`expect`; finding no row is a worker bug (below). (This borrows the `expect` and `limit` rules of the Fireweed
DSL, section 10.)

Zero rows where `expect` requires one, or more rows than `expect` allows, is a failed action, not a
no-op. A `where` effect lets "lock all of this week's entries" be one effect instead of one per key;
the worker may still list keys when it wants an exact set. For a selector
effect, a count outside the declared `expect` is a business rejection: `expect_unmet`, a
`precondition_failed`, recorded (3.6a). The selection runs in the action's own transaction at the
effect's position, so it can differ from the worker's snapshot only through earlier effects of the
same action, and the author declared the bound. A key effect that finds no row is different: the
lock and `SERIALIZABLE` keep the row the worker read in place, so no row means a worker bug, which
is `effects_rejected` (rolled back, not recorded).

### 3.3 Order and conflicts

- Effects apply in array order, one statement each, on the one connection. A later effect sees an
  earlier one's result. A `where` effect locks up to `limit + 1` matching rows in key order before it
  checks `limit` and `expect`, so lock order is deterministic for any executor, including one that
  runs below `SERIALIZABLE`.
- **Version 1 rejects two `key` effects on the same `(record, key)`** with `effects_rejected` before any
  SQL runs. That covers update-twice, update-then-delete and delete-then-insert of one key. A worker
  that wants the end state of a row emits one effect for it. A record that has a `where` effect has
  no other effect in the reply (the overlap cannot be checked before SQL). The restriction is easy to relax later
  and impossible to tighten, so it starts strict (open question 1).
- Delete-then-insert with *different* keys is allowed, and so is any order across different rows.
- Foreign keys: the worker may list parents before children, or children's deletes before
  parents'. To remove an ordering burden, the prepared app's foreign keys SHOULD be
  `DEFERRABLE INITIALLY DEFERRED`; the host then runs `SET CONSTRAINTS ALL IMMEDIATE` after the last
  effect and before the receipt insert, so a violation is raised inside the transaction and maps to
  `FOREIGN_KEY`, not to an unknown commit. A deferred violation is found only at that check, so it
  names no effect: its `failed` is `kind: "constraint-check"` with no index, and the receipt of its
  recorded rejection holds none. Non-deferrable constraints are checked per statement as today and
  name the effect's index.
- Unique constraints are checked per statement; the array order decides (delete before insert of a
  value another row holds).

### 3.4 Limits

| Limit | Default | Hard ceiling | Source |
| --- | --- | --- | --- |
| Effects and messages per action, together | 256 | 256 (UMF's bound, CONTRACT-911), checked in `parse_reply` | fixed by the host (`MAX_EFFECTS`) |
| Messages per action | 100 | 500 | `max_messages_per_action` in the prepared command (`StageLimits`), `MESSAGE_LIMIT` beyond |
| Encoded message bytes per action | 1 MiB | 4 MiB | `max_bytes_per_action` in the prepared command, `MESSAGE_LIMIT` beyond |
| Reply bytes (outcome, effects, messages) | 4 MiB | 4 MiB | unchanged `_MAX_MESSAGE` |
| Input bytes (snapshot and inputs) | 4 MiB | 4 MiB | unchanged |
| Rows matched by one `where` effect (`limit`) | 1000 | 1000 | per effect, `limit_exceeded` beyond; with `on_limit: step` the call returns a `step` and a cursor instead (CONTRACT-912, built) |
| Rows per table in the snapshot | 1000 | 1000 | unchanged; see open question 4 |
| Worker time, statement time | 20 s | 20 s | unchanged; the whole action must fit |

Over the effect-count, reply-byte or snapshot limits the whole reply is rejected with `effects_rejected` (rolled back, not recorded). A `where` over its `limit` is the recorded `limit_exceeded` of 3.5, and message limits follow the table in 3.5.

### 3.5 Codes

New business codes are minimal because most failures are already typed:

| Code | Status | Meaning |
| --- | --- | --- |
| `effects_rejected` | `unavailable` | The worker's reply broke a rule (shape, limit, duplicate row, a key effect that finds no row, a snapshot over its cap, unknown record/field, or `CHECK`/`NOT NULL`/type violation). A bug in the trusted worker or its preparation, never the caller's fault. Rolled back; callers should not blindly auto-retry a deterministic worker bug. |
| `MESSAGE_LIMIT` | `precondition_failed` | A limit on what the action stages, deterministic for its data: messages per action, bytes per action, one payload, header count or header bytes. Recorded; the caller needs a new key and a smaller action. |
| `expect_unmet`, `limit_exceeded` | `precondition_failed` | A selector effect's row count was outside its `expect`, or its `where` matched more than `limit`. Recorded. Callers see `limit_exceeded` only for this; the messaging store's `limit_exceeded` (CONTRACT-007's full-queue code) is mapped to `backpressure`. |
| `backpressure` | `unavailable` | Pressure that time can clear: a resource's `max_pending_bytes`, a serialization failure, a deadlock, or the bounded wait for the action lock. Rolled back, not recorded; retry with the same key. |
| `FOREIGN_KEY`, `DUPLICATE_KEY` | `precondition_failed` | Unchanged; now can come from any effect. |
| `permission_denied`, `permission_revoked`, `permission_expired` | `denied` | A message resource's `messaging/stage/<resource>` grant failed at use (existing ledger codes). |
| `ledger_unavailable` | `unavailable` | The permission ledger could not be read at use; fail closed and roll back. |
| `provider_unconfirmed` | `uncertain` or `unavailable` | `uncertain` only when COMMIT's result is unknown; any earlier driver failure is `unavailable`. |

This changes today's behaviour in one way: errors before COMMIT is sent stop reporting `uncertain`.
That is a correction, since they are certain rollbacks, and callers already retry both statuses with
the same key.

**Message limits, one table.** A limit that the action's own data decides is a recorded rejection; a limit that the queue's state decides is retryable backpressure.

| Limit | Set by | Outcome |
| --- | --- | --- |
| Messages per action | the smaller of the declaration's `messages.max` and the operator's `StageLimits.max_messages_per_action` | `MESSAGE_LIMIT`, recorded |
| Encoded bytes per action | `StageLimits.max_bytes_per_action` | `MESSAGE_LIMIT`, recorded |
| One payload's bytes, header count, header bytes | `Limits.max_payload_bytes`, `max_headers`, `max_header_bytes` | `MESSAGE_LIMIT`, recorded (never retryable backpressure: the same message is over the limit every time) |
| Pending bytes of a resource | `Limits.max_pending_bytes` | `backpressure`, not recorded |

Every rejection names the failing item. The result carries `failed: {"kind": "effect" | "constraint-check", "index": n}` beside the code: the position in the reply (effects first, then messages in order), absent for a deferred constraint (3.3). An unrecorded error leaves no receipt, so its index lives only in that response and the audit.

A partial failure has no business code of its own: the transaction rolls back every effect and
message, and the code names the first thing that failed.

### 3.6 Receipt and replay

`batten_guard.receipts` has the columns `key`, `binding`, `code`, `result jsonb` and, for `/2`, `issued_at`. Profile `/2` stores an
envelope instead of the bare outcome:

```json
{ "v": 2, "outcome": { "ok": true, "...": "..." },
  "effects": 4,
  "messages": [ { "resource": "timesheet-events", "id": "m-3f0a...c1" } ] }
```

The envelope records what was applied (counts, not row values, so the receipt table stays small and
holds no data the app tables do not already hold) and the staged message IDs. Both initial success
and replay return `{**outcome, "status": "applied" | "recovered", "messages": [...]}` (with
`status`, `messages`, and `failed` forbidden inside `outcome` so host fields cannot collide with
business fields); replay applies nothing. The binding hash is
unchanged (identity, operation, inputs), so one receipt covers the whole action. A profile `/2`
store is a fresh installation (the guard never migrates), so no old-shape receipt is read.

### 3.6a Receipt retention

*Built (see Scope), as CONTRACT-911 defines it; the text below is the design. Profile `/1` keeps receipts and never prunes.*

Replay only works while the receipt exists. A pruned receipt would let an old retry run the action
a second time. The Fireweed DSL closes that with an `issued_at` on each request and a per-space
horizon (section 10). Proposed for `/2`, with all four invariants together:

1. **`issued_at`** is strict UTC RFC 3339, minted by the caller and resent unchanged on every retry;
   it is part of the binding. Relative strings (`"now"`, bare dates) are refused, because accepting
   `"now"` would defeat the horizon.
2. **Future skew:** `issued_at` more than 5 minutes ahead of the store clock is `invalid`.
3. **Persisted monotonic horizon.** Receipts are retained for an operator-set period (default one day, `retention_ms` in the prepared command; the
   originally proposed 30 days was not adopted). A prune first advances the horizon row to `now - retention`; a key whose `issued_at` is
   before `max(horizon, now - retention)` is refused with `receipt_expired` and never re-run, even
   after a clock rewind. The store clock (database time) is the one authority for `now`, `issued_at`
   checks and expiry.
4. **Deterministic rejections are recorded; errors are not.** The host runs the effects and staged
   messages inside a savepoint taken before the first effect. A deterministic rejection against
   committed data rolls back to the savepoint, writes a receipt holding the rejection code and the
   failing index when there is one (no effects, no message IDs) and commits that receipt in the
   enclosing transaction; nothing the effects or stage wrote survives (see the CONTRACT-007 text
   in section 5); a retry of the key replays it identically, even if the conflicting
   row has since changed, and a caller that wants to try again uses a new key.

   | Recorded rejection | Unrecorded error (roll back everything, no receipt) |
   | --- | --- |
   | worker refusal, `DUPLICATE_KEY`, `FOREIGN_KEY`, `expect_unmet`, `limit_exceeded` (a `where` over its `limit`), `MESSAGE_LIMIT` (3.5) | `invalid`, `permission_denied`/`revoked`/`expired`, `ledger_unavailable`, `receipt_expired`, `invocation_conflict` |
   | | serialization failure, the bounded lock wait, `unavailable`, `backpressure` (`max_pending_bytes`, transient), `effects_rejected` (worker bug, a key effect that finds no row, the 1000-row snapshot cap), unknown COMMIT (`uncertain`) |

   Confirmed rollback is reported as rollback and an unknown COMMIT as `uncertain`, never mixed.

This needs the host to carry `issued_at` with the call (open question 11). Pruning needs a login that may delete: the local host's own login does, and on a hosted store the
runtime login cannot, so `batten-databricks receipts-prune` runs `prune(dsn)` with the schema owner's
login. Nothing schedules it. Read-only operations (`snapshot`, `observe`) carry no key and write no receipt, as
today; a profile may mark other self-fenced operations caller-key-optional, but every action that
creates rows or stages messages needs a key.

### 3.7 `observe`

`observe` stays a read-only transaction that never runs the worker. With a receipt it returns the
recovered result including message IDs; without one it returns `uncertain` /
`outcome_not_observed` on profile `/1`, and `not_found` on `/2` (the lookup of CONTRACT-911, which
admits only the key and its `issued_at`). Because messages commit with the receipt, one receipt lookup answers
"did the action and its messages happen"; a caller needs no separate message `lookup` (the messaging
store's own `lookup`, which stays optional).

## 4. Part 2: messages in the same transaction

### 4.1 Worker reply `messages`

Each message: `resource` (a messaging requirement ID declared by the application), `payload`
(`profile` plus a JSON `value`), optional `headers`, optional `correlation_id`. The worker does
**not** choose `message_id` or `causation_id`: the host sets

```
message_id   = "m-" + hex(sha256("batten.action.message/1\0" || receipt_key || "\0" || str(ordinal)))[:32]
causation_id = "a-" + hex(sha256("batten.action.cause/1\0" || receipt_key))[:32]
```

so IDs are deterministic from the invocation key, domain-separated and canonically framed so
`(receipt_key, ordinal)` pairs cannot collide (for example `("k1", 0)` versus `("k", 10)`), and a
stranger's worker output cannot collide with another action's IDs. The same key always derives the
same IDs, which is what makes `lookup` and recovery work. The host encodes `value` with the
requirement's configured codec (today the UTF-8 JSON codec; note `PayloadCodec.encode` and
`validate` are `async`, so encoding runs on the event loop) and validates headers with the same
checks `Messaging.validate` runs for `publish`.

### 4.2 Store entry point

The portable contract already fixes the vocabulary; this proposal supplies the provider side (the
shipped code names it as free functions on a `StageTarget`, shown below).
`Channel.stage(message, *, transaction)` is unchanged and still refuses when no issuer exists. The
action host does not expose it to application code in version 1; the host itself calls the same
provider operation for each reply message, which keeps "application input cannot mint a
`TransactionContext`" true.

Portable (in `batten.messaging`), already in CONTRACT-007:

```python
@dataclass(frozen=True)
class StagedPublication:
    message_id: str            # not an acceptance receipt

class TransactionContext(Protocol):   # opaque; issued only by a qualified executor
    ...
```

Provider side (in `batten.postgres.messaging`, not portable, because it names psycopg):

```python
class PostgresTransaction:
    """The `TransactionContext` for one host-owned action transaction."""
    def __init__(self, issuer: "StageIssuer", connection: psycopg.Connection[Any],
                 *, actor: str, expires_at: float) -> None: ...
    # no driver access is exposed; the store reads the connection through the issuer

class StageTarget:
    """Where the outbox lives: its schema and scope."""
    schema: str
    scope: str

class StageIssuer:
    """Built once at admission; proves a connection reaches the outbox's database."""
    def __init__(self, target: StageTarget) -> None: ...
    def open(self, connection: psycopg.Connection[Any], *, actor: str,
             deadline: float) -> PostgresTransaction: ...

# free functions in batten.postgres.messaging, on a StageTarget (not methods on the store):
def lock_resources_sync(
    target: StageTarget,
    transaction: PostgresTransaction,
    requirements: Sequence[Requirement],
    started: float,
) -> None: ...   # pre-locks distinct target resource rows in sorted resource order

def stage_sync(
    target: StageTarget,
    transaction: PostgresTransaction,
    requirement: Requirement,
    message: OutgoingMessage,
    limits: Limits,
    stage_limits: "StageLimits",
    started: float,
    publisher: str,   # the calling actor's subject, from the request (CONTRACT-030 rule 2)
) -> StagedPublication: ...

@dataclass(frozen=True)
class StageLimits:
    max_messages_per_action: int = 100       # ceiling 500
    max_bytes_per_action: int = 1_048_576    # sum of encoded payloads, ceiling 4 MiB
```

(`StagedPublication` is not an acceptance receipt, so the store does not expose a pre-commit
`PublicationReceipt` lookup; same-transaction duplicate resolution stays internal to `stage_sync`.)

`stage_sync` is synchronous because the action adapter currently runs its transaction on a worker
thread with a synchronous psycopg connection (`settled`), while the store's `publish` is async on
its own connection. Because `PayloadCodec`, `Ledger`, and `Observations` are all `async`, any
cross-thread bridge into the event loop must enforce bounded timeouts and clean cancellation; an
alternative worth evaluating during implementation is migrating `AppWorkerPostgres` to psycopg's
`AsyncConnection` so `publish` and `stage` share one async code path with no thread callbacks.

**Concurrency and `SERIALIZABLE` snapshot safety.** `AppWorkerPostgres` runs in `SERIALIZABLE`
isolation and takes its snapshot *before* spawning `worker.mjs` (up to 20 s), while standalone
`PostgresMessageStore.publish` runs in default `READ COMMITTED` via `ConnectionSource` (without
advisory lock `170086`) and currently inserts into `messaging_messages` before running
`SELECT ... FOR UPDATE` on `messaging_resources`. Because `READ COMMITTED` does not participate in
PostgreSQL SSI conflict detection and `SELECT ... FOR UPDATE` on an unmodified row does not advance
a `SERIALIZABLE` snapshot, a concurrent `publish` that commits while `worker.mjs` ran would be
invisible to `stage_sync`'s `SELECT SUM(payload_bytes)`—silently bypassing `max_pending_bytes`.
To close this:

1. Both `publish` and `stage_sync` acquire the resource lock **before** inserting into
   `messaging_messages` or summing `pending_bytes`, and bump a monotonic `publish_seq` column on
   `messaging_resources` (`UPDATE {s}.messaging_resources SET publish_seq = publish_seq + 1 ...`).
   In PostgreSQL `SERIALIZABLE`, attempting to lock/update a row that a committed `READ COMMITTED`
   `publish` modified after the snapshot started immediately raises `SerializationFailure`
   (`40001`, safe to retry with the same key) instead of reading stale pending bytes.
2. When an action stages to multiple resources, the host calls `lock_resources_sync` **before**
   the staging loop so all distinct target resource rows are locked and bumped in sorted resource
   order, regardless of message array order (preventing deadlocks).

**The action lock comes first.** The advisory lock (170086) is taken with a session-level
`pg_advisory_lock` on an autocommit connection *before* `BEGIN`, so a queued action's `SERIALIZABLE`
snapshot is taken after it holds the lock. A lock call inside the transaction would take the
snapshot at that statement and the waiter would fail `40001` once it got the lock. The wait is
bounded: `statement_timeout` is set to `lock_wait_ms` (default 20 s) first, and expiry is
`unavailable` / `backpressure`.

What `stage_sync` does, in the action's transaction and on its connection:

1. Verify `transaction` came from this store's issuer, is not poisoned, and has not expired; verify
   the connection is the one `open` saw and is still in a transaction. Failures here raise
   `transaction_invalid` (CONTRACT-007) and poison a valid enclosing transaction.
2. Re-run the publish checks the async path runs: id/headers/payload size limits, topology digest
   match (`binding_changed`) on the pre-locked resource row, pending-byte cap (`max_pending_bytes`),
   and subscription count match.
3. Insert the message with `ON CONFLICT DO NOTHING`; on conflict compare digests in the same
   transaction: same digest returns the same `StagedPublication` and adds no deliveries; a different
   digest raises `id_conflict`.
4. Enforce `StageLimits` (per-action message count and encoded byte sum, in `stage_all` after the
   effects ran, so a breach rolls back to the savepoint and is recorded; windowed rate limiting is
   deferred in v1—see open question 3).
5. Insert one `ready` delivery per subscription.

**Poisoning on failure (TP-3).** Raising a Python `MessagingError` after a successful `SELECT` does
not abort a PostgreSQL transaction on its own. Whenever `stage_sync` raises (whether from a
database error or a Python-checked limit, `id_conflict`, or `binding_changed`), it marks
`PostgresTransaction` poisoned (so any further `stage_sync` call raises `transaction_invalid`)
**and** aborts the PostgreSQL transaction/subtransaction via a failing SQL statement before raising
so a caller cannot commit earlier `app_data` writes without rolling back (or rolling back to its
own savepoint when recording a rejection per section 3.6a). `stage_sync` never commits, never opens
a connection, and never swallows an error.

### 4.3 Same database

PostgreSQL has no cross-database transactions, so the host must prove the outbox tables live in the
action's database; "two connections to one database" and "single-store" declarations stay
insufficient, as CONTRACT-007 says. The host decides it, at admission, by a shared installation
nonce:

1. **Schema creation (deterministic migrations):**
   - Messaging component migration 2 adds the single-row `{schema}.messaging_installation` table
     (`id boolean PRIMARY KEY DEFAULT TRUE CHECK (id), messaging_nonce text NOT NULL`) and
     `messaging_resources.publish_seq bigint NOT NULL DEFAULT 0`.
   - The guard schema gets a `messaging_installation` row of its own (local install and
     `HostedWorkerPostgres.provision` alike), holding the same nonce once linked.
2. **Administrator linkage (one transaction, separate from `postgres/_migrate.py`):**
   Because `postgres/_migrate.py` runs deterministic, digest-pinned migrations as `{schema}_owner`
   and `Grant` targets only `<schema>_runtime`, random nonce pairing and guard-role grants cannot
   live inside migration 2. Instead, an explicit administrator linkage step runs in one admin
   transaction after both `batten_guard` and `{schema}` exist: it writes one random
   `messaging_nonce` into both `batten_guard.installation` and `{schema}.messaging_installation`,
   and grants `batten_guard_runner` its minimum messaging access (section 4.5). On a managed
   database only the schema's owner may grant on it, so the step sets that owner role (which the
   administrator can assume) for the statements on the messaging schema.
3. **Admission check:** `StageIssuer` is built only if the action connection (with
   `SET LOCAL search_path = pg_catalog` and schema-qualified table names) reads
   `batten_guard.installation.messaging_nonce` and `{schema}.messaging_installation.messaging_nonce`,
   the store's own `ConnectionSource` reads the same nonce from `{schema}.messaging_installation`,
   and the store's `prepare` topology check passes on both.
4. Otherwise the host does not build an issuer, `transactional_publish` is refused as `unsupported`
   in assessment, and an application whose actions declare `messages` fails admission. It never
   falls back to publishing after commit.

| Host | Messaging store | Result |
| --- | --- | --- |
| Databricks | PostgreSQL store from the stores binding (same Lakebase database as `app_data`) | Supported, once provisioned with the nonce. Needs qualification on a workspace (direct sessions, scale to zero). |
| Local, PostgreSQL profile | The host's own outbox (`batten_messaging`, scope `local`), installed beside the guard schema in the same pgserver database and read by `OutboxConsumer` | Supported. `PostgresMessageStore` is not used here; only the Databricks host builds it (`hosting/databricks/_capabilities.py`). |
| Local, any other store | SQLite file (a different file) | Refused at admission with `unsupported`. The author can still publish from a hook after commit (not atomic). |

### 4.4 Permissions and operator limits

CONTRACT-027 has no runtime prompts: an application can only use what its deployed manifest asked
for and an operator approved. So:

- An action's messages target only resources named in that action's declaration
  (`prepared.json`, section 7) and in the application's `messaging` requirements, which must list
  the `publish` and `stage` operations (the shipped host does not support the
  `transactional_publish` feature name: declaring it fails admission). Admission cross-checks
  every channel in the prepared command (`channels`, 7.1) against `settings.messaging`
  and refuses mismatches before serving. A worker naming any other resource at runtime is
  `effects_rejected`.
- **Distinct permission request kind `messaging/stage/<resource>`.** Today `capabilities/_declared.py`
  and `capabilities/_permissions.py` (`GUARDED["messaging"] = "messaging/resource"`) collapse every
  `messaging:<op>:<resource>` onto one ledger key `messaging/resource/<resource>`, which cannot
  separate `publish` from `stage`. To let operators approve or revoke action staging independently
  of standalone `publish`, add a distinct permission request kind `messaging/stage/<resource>`
  (following `graph/write/<name>` and `ontology/invoke/<a>`), emitted whenever a messaging
  requirement includes the `stage` operation and only then. It adds a row to the CONTRACT-027
  table (section 5): risk `routine`, approver `operator`. It does not replace
  `messaging/resource/<id>`: that request still exists for the requirement's other operations and
  is approved separately, so a release that stages needs both approved. `PermissionGuard._key` maps
  `messaging:stage:<id>` to the new key and every other messaging operation to the old one, and
  admission refuses a channel an action emits to unless its requirement lists `stage` (otherwise no
  stage request exists and every emitting action would be denied at run time).
- At use, before any SQL for the first message, the Databricks host reads `LiveGrants.status(key)` (not the
  boolean `PermissionGuard.allowed()`) once per distinct resource so it can surface
  `permission_denied`, `permission_revoked`, or `permission_expired` on `denied`, and fail closed
  with `unavailable` / `ledger_unavailable` if the ledger cannot be read. The local host has no
  permission ledger: its `stage_gate` is unset and an unset gate passes, so the check is not built
  there and the operator who runs a local host trusts the prepared declaration.
- If `AppWorkerPostgres` stays synchronous, the ledger check and codec calls run in the event loop
  via a host-supplied callback with strict timeout and cancellation bounds so a slow or shutting-down
  loop cannot wedge the transaction thread while holding the advisory lock. A grant revoked between
  the check and COMMIT is the same tiny window every capability has today (use-time check, then act).
- Operator limits: `StageLimits` above (from the prepared command: 100 messages and 1 MiB per
  action by default, ceilings 500 and 4 MiB), the existing `Limits.max_payload_bytes`, `max_headers`,
  `max_header_bytes`, and `max_pending_bytes`. Defaults are conservative and an operator can only
  lower the ceilings in section 3.4. Windowed rate limiting is deferred in v1 (open question 3).
- Audit: emit `messaging:stage:<resource>` audit frames (carrying action key, message count, and
  final outcome—never payload or headers) **after** the transaction settles (`ok`, `rolled_back`,
  or `uncertain`), not pre-COMMIT, alongside the action's own audit frame. UMF frames carry no
  actor, so the host takes the actor for `publisher` and for audit from the request, as
  CONTRACT-030 rule 2 requires ("as whom"); frames never supply authority or identity.

### 4.5 Guard-role access to the messaging schema

`batten_guard_runner` currently has no access to the messaging schema. Note two constraints in the
current codebase: `batten_guard_runner` is a single cluster-wide role name (not per-schema like
`{schema}_runtime`), and `postgres/_migrate.py`'s `Grant` model only grants whole-table privileges
to `<schema>_runtime`.

**Recommended: `SECURITY DEFINER` stage function (open question 5).** Owned by `{schema}_owner`
with `SET search_path = pg_catalog`, granted `EXECUTE` to `batten_guard_runner` (and `{schema}_runtime`
so standalone `publish` and `stage` still share one SQL implementation). `batten_guard_runner` gets
only `USAGE` on `{messaging}`, `SELECT` on `{messaging}.messaging_installation`, and `EXECUTE` on
the stage function—no direct table privileges on `messaging_resources`, `messaging_messages`, or
`messaging_deliveries`, and no write privilege on the integrity column `topology`.

**Alternative: direct minimal table grants** (issued by the administrator linkage step, not
`_migrate.py`):

| Object | Privilege | Why |
| --- | --- | --- |
| schema `{messaging}` | USAGE | |
| `messaging_resources` | SELECT; UPDATE on `publish_seq` only | `FOR UPDATE` + `publish_seq` bump without granting write access to `topology` |
| `messaging_subscriptions` | SELECT | fan-out list |
| `messaging_messages` | SELECT, INSERT | stage and same-transaction duplicate check |
| `messaging_deliveries` | SELECT, INSERT | one `ready` row per subscription |
| `messaging_installation` | SELECT | nonce check |

No UPDATE or DELETE on messages or deliveries, so an action can add work but not settle, rewrite or
erase it. Direct grants keep the publish logic in Python at the cost of a wider table-privilege
surface on a cluster-wide role.

### 4.6 What is atomic and what is not

Atomic with the action: the app rows, the receipt, the message row, and its delivery rows. They
commit or roll back together.

Not atomic, and stated so in docs and contract:

- **Consumers.** A consumer sees a message only after COMMIT, may see it later than the browser's
  response, and handles it at least once. Work done by a handler is not part of the action.
- **Acknowledgement** is not enlisted in the transaction (as CONTRACT-007 already says for v1).
- **Notifications** are not sent in the transaction. "Message everyone whose week is short" is one
  queue message per recipient (or one batch message) that a consumer turns into a `notify` send
  later; the notify ledger's key deduplicates a redelivery. A notification is at least once and can
  arrive before the browser sees success or after a retry.
- Anything outside the database: brokers, email, webhooks. This is an outbox, not a distributed
  transaction.
- Ordering across messages is not promised beyond the delivery sequence the store already has.

**Edge cases, stated explicitly.** (a) A rejected or rolled-back action stages and emits nothing,
even though a worker refusal persists its own receipt: the receipt holds no message IDs. (b) The
pending-bytes check locks the resource row for the rest of the transaction, so concurrent stagers
to one resource serialize on it. Under `SERIALIZABLE` with the advisory lock that is already true (the lock is taken
before the transaction begins; 4.2); an executor at a weaker isolation level must keep that lock
and accept the contention.

**Relationship to `CONTRACT-030` (declarative effects) and `ADR-020`.** `CONTRACT-030` defines
static, post-commit declarative effects (`batten.effects`) attached to operations and explicitly
excludes dynamic fan-out over rows in v1; SD-006 covers dynamic, data-dependent messages emitted
by an action inside its transaction. The two do not compete: `StageIssuer` also answers
`CONTRACT-030`'s open question 2 if declarative `messaging.publish` effects are later enlisted in
the action transaction, and both must reconcile with `umf.workflow` (`ADR-020` / `SD-005`) before
implementation.

### 4.7 Uncertainty and failure

- A failure before COMMIT is a certain rollback of the effects and messages. An *error* (table in
  3.6a) leaves no receipt: status `unavailable`, retry with the same key. A deterministic *rejection*
  commits a rejection receipt with no effects and no message IDs: replay returns it, and trying
  again needs a new key.
- A failure during COMMIT (lost connection, timeout) is `uncertain`. The caller retries with the
  same key (`invoke`, or `observe` first). If the transaction did commit, the receipt is found and
  the recovered result carries the deterministic message IDs; if it did not, the action runs again
  and re-derives the same IDs. Either way no duplicate message exists, because the receipt and
  `message_id` unique constraint are in the same transaction.
- A message delivered twice to consumers is possible (lease expiry); consumers are idempotent by
  `message_id`.
- `StagedPublication` is not an acceptance receipt: it appears in the receipt only after COMMIT, and
  `lookup` (which requires `idempotent_publish`) may confirm any ID independently.

### 4.8 Limits

See `StageLimits` (4.2) and section 3.4. Additionally the reply byte cap covers messages, and the
store's existing limits (payload 256 KiB, headers 4 KiB and 32 entries, 64 MiB pending per
resource, message retention, deduplication window) apply to each staged message exactly as to
`publish`.

## 5. Contract text (proposed; not applied in this pull request)

### CONTRACT-015, replacing the sentence "It receives a bounded snapshot and returns a read result or a typed row change."

> It receives a bounded snapshot and returns a read result, or a reply that declares an ordered,
> bounded list of typed row changes and, optionally, messages to stage. Under preparation profile
> `umf.app.local-postgres/2` the host applies every row change and stages every message in the one
> transaction that holds the guard decision and the receipt: all of them commit or none do, and one
> receipt covers the whole action, so replay with the same key re-applies nothing. Key-addressed
> changes affect exactly one row and carry no `expect` (a missing row rejects the whole reply as a
> worker fault); bounded `where`-addressed changes require an access term on a key or indexed
> field, an `expect` and a `limit`; two `key` changes of the same record and key are
> refused; counts and byte sizes are bounded by the prepared declaration and the operator. A reply that
> breaks any rule is rejected whole. The worker cannot select a table outside its declaration, a messaging resource outside its
> action's declaration, a message ID, or a database principal. Profile `/1` keeps its zero-or-one
> effect rule.

### CONTRACT-027, adding a row to the resource-kind table

> | Messaging stage | `messaging/stage/<id>` | routine | quota | operator |
>
> Requested only for a messaging requirement that lists the `stage` operation, and separate from
> `messaging/resource/<id>`: staging in an action's transaction needs both approved.

### CONTRACT-007, replacing the `transactional_publish` paragraph under "Transaction participation"

> A composition MUST refuse `transactional_publish` unless its host owns the connection that runs
> the unit of work and has proved that connection reaches the store's own database. A host that
> qualifies (today: the host's action executor with a PostgreSQL store that shares a database
> installation nonce with the application's guard schema) MAY issue a `TransactionContext` for that
> connection to the provider, and only to the provider. Two connections to one database, a Lakebase
> binding or a UMF `single-store` declaration remain insufficient on their own. A provider on a
> different database or file (for example the SQLite store) MUST refuse. Kafka transactions and an
> outbox relay to a broker are different guarantees. What commits atomically is the unit of work's
> rows and the message and its deliveries; consumer handling, acknowledgement, notifications and
> any external effect are not enlisted and are at least once.
>
> This replaces the sentence "A failure poisons the enclosing unit of work; the executor MUST roll
> it back" in "Transaction participation": the unit of work is the part of the transaction that
> follows a savepoint taken before its first effect, not the whole transaction. A failure of `stage`
> poisons that unit of work and the executor MUST roll back every row change and staged message in it. An executor MAY then record the rejection: after rolling back to a
> savepoint taken before the unit's first effect, it commits a receipt (the code, the failing
> index when there is one, no effects, no message ids) in the same enclosing transaction. Nothing
> that was staged survives.

New conformance cases, replacing "refused" with:

| ID | Case | Expectation |
| --- | --- | --- |
| TP-1 | Stage then commit | Message and every delivery visible after commit, not before; a consumer in another connection does not see them mid-transaction. |
| TP-2 | Stage then rollback | No message, no delivery, no `lookup` result. |
| TP-3 | Stage fails on a limit, then the unit of work continues | Provider marks the `TransactionContext` poisoned (subsequent `stage` calls raise `transaction_invalid`) and aborts the PostgreSQL transaction so the caller cannot commit earlier writes. |
| TP-4 | Repeat `stage` of the same ID in one transaction | Same `StagedPublication`; one set of deliveries. |
| TP-5 | Same ID, different content | `id_conflict`; rollback. |
| TP-6 | Foreign context (another store's, expired, another connection, another actor) | `transaction_invalid` (CONTRACT-007); nothing written; poison any valid enclosing scope. |
| TP-7 | Different database or SQLite store | Assessment refuses `transactional_publish` with `unsupported`. |
| TP-8 | Commit outcome unknown, retry with the same key | At most one message; `lookup` finds it iff the action committed. |
| TP-9 | Ungranted, revoked or expired `stage` | Ledger code on `messaging/stage/<resource>`, nothing written, rest of the transaction rolled back by the host. |
| TP-10 | Standalone `publish` while another transaction is open | Never joins it. |
| TP-11 | Concurrent `publish` commits while a `SERIALIZABLE` action runs before `stage` | `stage` raises `SerializationFailure` (`40001` -> `unavailable`), never silently bypassing `max_pending_bytes` on a stale snapshot. |

`transactional_publish` also gets "Requires `idempotent_publish`" in the feature table, since
recovery depends on `lookup`.

## 6. Schemas

### 6.1 New schema `worker-reply.schema.json` (`batten.bundle.worker-reply`, version 2)

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "batten.bundle.worker-reply/2",
  "type": "object",
  "required": ["outcome", "effects"],
  "properties": {
    "outcome": {
      "type": "object",
      "required": ["ok"],
      "properties": { "ok": { "type": "boolean" }, "code": { "type": "string" } },
      "not": {
        "anyOf": [
          { "required": ["status"] },
          { "required": ["messages"] },
          { "required": ["failed"] }
        ]
      },
      "if":   { "properties": { "ok": { "const": false } } },
      "then": { "required": ["code"] }
    },
    "effects":  { "type": "array", "maxItems": 500, "items": { "$ref": "#/$defs/effect" } },
    "messages": { "type": "array", "maxItems": 500, "items": { "$ref": "#/$defs/message" } }
  },
  "if":   { "properties": { "outcome": { "properties": { "ok": { "const": false } } } } },
  "then": { "properties": { "effects": { "maxItems": 0 }, "messages": { "maxItems": 0 } } },
  "additionalProperties": false,
  "$defs": {
    "id": { "type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$" },
    "scalar": { "type": ["string", "number", "boolean", "null"] },
    "predicate": {
      "description": "A typed tree: one operator per object; the host checks fields, depth 8, 64 nodes, 64 `in` values and the access term",
      "type": "object", "minProperties": 1, "maxProperties": 1,
      "properties": {
        "and": { "type": "array", "minItems": 1, "items": { "$ref": "#/$defs/predicate" } },
        "or":  { "type": "array", "minItems": 1, "items": { "$ref": "#/$defs/predicate" } },
        "not": { "$ref": "#/$defs/predicate" },
        "eq":  { "$ref": "#/$defs/comparison" }, "ne":  { "$ref": "#/$defs/comparison" },
        "lt":  { "$ref": "#/$defs/comparison" }, "lte": { "$ref": "#/$defs/comparison" },
        "gt":  { "$ref": "#/$defs/comparison" }, "gte": { "$ref": "#/$defs/comparison" },
        "in":  { "type": "array", "minItems": 2, "maxItems": 2,
                 "prefixItems": [ { "type": "string" },
                                  { "type": "array", "minItems": 1, "maxItems": 64, "items": { "$ref": "#/$defs/scalar" } } ] }
      },
      "additionalProperties": false
    },
    "comparison": { "type": "array", "minItems": 2, "maxItems": 2,
                    "prefixItems": [ { "type": "string" }, { "$ref": "#/$defs/scalar" } ] },
    "byKey": {
      "required": ["key"],
      "not": { "anyOf": [ { "required": ["where"] }, { "required": ["limit"] }, { "required": ["expect"] } ] }
    },
    "byWhere": {
      "required": ["where", "expect"],
      "not": { "required": ["key"] }
    },
    "effect": {
      "oneOf": [
        { "properties": { "kind": { "const": "insert" } },
          "required": ["record", "kind", "values"],
          "not": {
            "anyOf": [
              { "required": ["key"] },
              { "required": ["where"] },
              { "required": ["expect"] },
              { "required": ["limit"] }
            ]
          }
        },
        { "properties": { "kind": { "const": "update" } },
          "required": ["record", "kind", "values"],
          "oneOf": [ { "$ref": "#/$defs/byKey" }, { "$ref": "#/$defs/byWhere" } ]
        },
        { "properties": { "kind": { "const": "delete" } },
          "required": ["record", "kind"],
          "not": { "required": ["values"] },
          "oneOf": [ { "$ref": "#/$defs/byKey" }, { "$ref": "#/$defs/byWhere" } ]
        },
        { "properties": { "kind": { "const": "assert" } },
          "required": ["record", "kind", "expect"],
          "not": { "required": ["values"] },
          "oneOf": [ { "$ref": "#/$defs/byKey" }, { "$ref": "#/$defs/byWhere" } ]
        }
      ],
      "properties": {
        "record": { "$ref": "#/$defs/id" },
        "kind":   { "enum": ["insert", "update", "delete", "assert"] },
        "key":    { "type": ["string", "integer"] },
        "where":  { "$ref": "#/$defs/predicate" },
        "expect": { "type": "object",
                    "required": ["min", "max"],
                    "properties": {
                      "min": { "type": "integer", "minimum": 0 },
                      "max": { "type": "integer", "minimum": 0, "maximum": 1000 } },
                    "additionalProperties": false },
        "limit":  { "type": "integer", "minimum": 1, "maximum": 1000 },
        "values": { "type": "object", "minProperties": 1 }
      },
      "additionalProperties": false
    },
    "message": {
      "type": "object",
      "required": ["resource", "payload"],
      "properties": {
        "resource": { "$ref": "#/$defs/id" },
        "payload": {
          "type": "object",
          "required": ["profile", "value"],
          "properties": { "profile": { "$ref": "#/$defs/id" }, "value": {} },
          "additionalProperties": false
        },
        "headers": {
          "type": "object",
          "propertyNames": { "$ref": "#/$defs/id" },
          "additionalProperties": { "type": "string" }
        },
        "correlation_id": { "oneOf": [ { "$ref": "#/$defs/id" }, { "type": "null" } ] }
      },
      "additionalProperties": false
    }
  }
}
```

The schema's 500-item bounds are looser than the implemented one: effects and messages together
are capped at 256, the bound of CONTRACT-911, and checked by the host. The schema checks shape only. Record names, field lists, key types, `expect.min <= expect.max`,
effect and message counts, resource membership, duplicate `(record, key)` and byte sizes are checked by the host
against the prepared declaration, because they depend on the app.

### 6.2 `prepared.json` additions (diff against profile `/1`)

```diff
-  "format": "umf.app.local-postgres/1",
+  "format": "umf.app.local-postgres/2",
   "operations": ["submit_week", "merge_entries", "remind_short_weeks"],
   "records": [
-    { "id": "week",  "key": "id", "fields": ["id", "person", "state"] },
-    { "id": "entry", "key": "id", "fields": ["id", "week", "hours", "locked"] },
-    { "id": "person", "key": "id", "fields": ["id", "name", "email"] }
+    { "id": "week",  "key": "id", "fields": ["id", "person", "state"], "indexed": ["person", "state"] },
+    { "id": "entry", "key": "id", "fields": ["id", "week", "hours", "locked"], "indexed": ["week"] },
+    { "id": "person", "key": "id", "fields": ["id", "name", "email"], "indexed": [] }
   ],
+  "channels": {
+    "timesheet-events": { "resource": "timesheet-events", "mode": "queue",
+                          "subscriptions": ["work"], "profile": "json" },
+    "reminders":        { "resource": "reminders", "mode": "queue",
+                          "subscriptions": ["work"], "profile": "json" }
+  },
+  "max_messages_per_action": 200,
+  "max_bytes_per_action": 1048576,
+  "retention_ms": 86400000,
+  "future_skew_ms": 300000,
```

(`records` already exists in profile `/1`; the diff adds `indexed` to each entry. Effects and messages
together stay under the host's 256 (`MAX_EFFECTS`); per-action `reads`/`writes` maps from an earlier
draft are not in the shipped shape. `prepared.json` uses `"format"`, matching `_app_cli.py`; Databricks deployment admission in
`hosting/databricks/_deployment.py` also pins `worker.mjs` under `umf.app.hosted-postgres/1`, which
bumps to `umf.app.hosted-postgres/2` alongside `umf.app.local-postgres/2`.)

The `bundle.schema.json` manifest does not change: the manifest pins digests of `prepared.json` and
`worker.mjs`, and the new capability lives inside those pinned files and the format ID.

## 7. What the compiler must emit

The UMF compiler (`umf` / `umf-codegen`) is a separate repository and is not edited here. For
profile `/2`:

1. `prepared.json` `format` is `umf.app.local-postgres/2`, each record entry lists its `indexed`
   fields (used to validate `where` clauses), and the top-level `channels`, `max_messages_per_action`, `max_bytes_per_action`, `retention_ms` and
   `future_skew_ms` of 6.2 carry the message and receipt bounds (a per-action `reads`/`writes` map
   is not built).
2. `worker.mjs` prints the reply of 6.1: `{"outcome", "effects": [...], "messages": [...]}`.
   `messages` is optional in the schema for `/1` reply compatibility, while `/2` workers SHOULD
   emit both arrays (empty when none); `outcome.ok === false` implies both empty, and `outcome`
   never uses host-reserved keys (`status`, `messages`, `failed`).
3. Effects are keyed by primary key (or `where` with `expect`), never two `key` effects for one
   `(record, key)`, and listed in an order valid for non-deferrable constraints; `umf-codegen`
   (which generates the DDL called by `prepared.py:_ddl`) SHOULD emit foreign keys as
   `DEFERRABLE INITIALLY DEFERRED`.
4. `messages` carry `resource`, `payload.profile`, `payload.value`, optional `headers` and
   `correlation_id`; the worker never produces IDs.
5. The worker is deterministic given its inputs, which include the `now` the host passes with each
   call (the hosted worker passes the application's clock, `datetime.now(UTC)`, on every call, so a re-run
   after a retry can see a later `now`; the local host passes no `now`, and on both hosts the
   database clock decides receipt times and expiry). The host re-runs it on retry and only the receipt decides what happened. It
   must not call the network or read any other clock.
6. `where`/`expect`/`limit` and `assert` effects are optional; a worker that lists every key keeps
   working. `where` is a bounded predicate tree over declared fields (3.2) with an `eq` or `in`
   access term on the key or an indexed field.
7. A per-action `reads` list would let the host snapshot only those tables and shrink the 4 MiB input;
   it is not built (the host snapshots every declared table, at most 1000 rows each).

## 8. Implementation outline (the order slice 1 follows; this PR carries none of it)

1. `worker-reply.schema.json`, `prepared.json` schema (`format: umf.app.local-postgres/2`,
   `records[].indexed`, `actions`), Databricks `umf.app.hosted-postgres/2` pin, and admission
   cross-checks between `prepared.json` channels and `settings.messaging`; reject mismatched profile/host.
2. `AppWorkerPostgres._write`: take the advisory lock on an autocommit connection (bounded by
   `lock_wait_ms`), then `BEGIN`, `SET LOCAL search_path = pg_catalog`, validate, check
   `LiveGrants.status("messaging/stage/<resource>")` (Databricks host only), apply effects, pre-lock message resources in
   sorted order, stage messages, `SET CONSTRAINTS ALL IMMEDIATE`, receipt envelope, status
   refinements, post-settlement audit. `HostedWorkerPostgres` inherits. (Evaluate moving
   `AppWorkerPostgres` to `AsyncConnection` to remove the sync/async thread bridge.)
3. `lock_resources_sync` / `stage_sync` (free functions on a `StageTarget`), `StageIssuer`, `PostgresTransaction`
   (with PostgreSQL-side abort poisoning for TP-3), deterministic messaging component migration 2
   (`messaging_installation` + `messaging_resources.publish_seq`), `batten_guard.installation` in
   local `GuardedPostgres._install`, and an explicit administrator linkage step for nonce pairing
   and guard-role access (`SECURITY DEFINER` function or minimal grants).
3a. Local host: the host's own outbox (`batten_messaging`, scope `local`), installed beside the
   guard schema and paired by the same nonce, and `OutboxConsumer` to read it. `PostgresMessageStore`
   is not used on the local host; only the Databricks host builds it.
4. Host composition: build the issuer when the nonce matches; refuse otherwise; `stage` operation in
   requirements; new permission request kind `messaging/stage/<resource>` in `_declared.py` and
   `_permissions.py`.
5. Tests on native PostgreSQL (nightly): TP-1..TP-11 (including concurrent `publish` under
   `SERIALIZABLE`), commit-unknown by killing the connection, action rollback with FK failure
   mid-list, replay returning message IDs. The Databricks runs are the one statement in Scope; they
   are not a qualification.

## 9. Open questions

None of these blocks implementation. Each recommendation is the working decision unless the UMF author says otherwise.

1. **Same row twice in one reply.** (Fireweed lets later statements see earlier ones and allows it.) Recommend: reject in v1 (section 3.3). Relaxing later is
   compatible; tightening later is not.
2. **One transaction for the whole action, or per-effect-group partial success?** Recommend all or
   nothing; the author's examples (lock entries, merge) are inherently all-or-nothing.
3. **Rate limit for staged messages.** Recommend: defer windowed rate limiting in v1 and rely on
   per-action count/bytes plus `max_pending_bytes`. Computing a window via `COUNT(*)` on
   `messaging_messages` needs `scope = %s`, a dedicated index on
   `(scope, resource, publisher, accepted_at)`, and the `publish_seq` serialization bump (4.2) so a
   stale `SERIALIZABLE` snapshot cannot undercount concurrent `publish`es. Add it later once that
   index and counter path are qualified.
4. **Snapshot cap of 1000 rows per table.** (`where` effects remove the need to list keys but not the need to read them.) "Message everyone whose week is short" fails once a
   table passes 1000. Recommend: keep 1000 in v1, snapshot only `reads` tables, document clearly
   that the third example is capped at 1000 rows per read table in v1, and make a larger or
   filtered snapshot a separate design (a worker protocol change, owned with the compiler).
5. **Guard-role access to messaging tables.** Recommend a `SECURITY DEFINER` stage function (owned
   by `{schema}_owner`, `SET search_path = pg_catalog`, granted `EXECUTE` to `batten_guard_runner`
   and `{schema}_runtime`) rather than direct table grants (4.5). `batten_guard_runner` is a
   cluster-wide role name, direct grants do not fit `postgres/_migrate.py`'s `Grant` model, and both
   `publish` and `stage` can call the same function to keep one SQL path.
6. **Stage as its own permission operation.** Recommend yes, with a new permission request kind
   `messaging/stage/<resource>` (4.4), because reusing `messaging/resource` maps every messaging
   operation onto one ledger key and cannot separate `publish` from `stage`.
7. **Receipt envelope instead of a new table.** Recommend the envelope (3.6), for a fresh `/2`
   installation only, with `status`, `messages`, and `failed` reserved out of `outcome`.
   Alternative: a `batten_guard.action_messages` table.
8. **Status of pre-COMMIT failures.** Recommend `unavailable` (not `uncertain`) for failures known to
   have rolled back, and keep `uncertain` for an unknown COMMIT (applied to `/2` only). Note that
   callers should not blindly auto-retry `effects_rejected` (a deterministic worker bug).
9. **Compiler side.** Someone must own the UMF + `umf-codegen` change (reply shape, `actions` map,
   `records[].indexed`, deferrable FKs in DDL) in lockstep with this design, and decide whether the
   Studio author writes `messages` declaratively (a table action vocabulary) or through the
   vocabulary's own action syntax.
10. **Databricks qualification.** The runs in Scope are a first check, not a qualification: same-database atomicity on Lakebase still needs a fuller run on a real
    workspace before it may be called supported. Recommend probes covering mid-COMMIT session kill,
    concurrent `publish`/`receive` against a `SERIALIZABLE` action (TP-11), and scale-to-zero /
    short-lived Lakebase token rotation.
11. **Receipt retention and horizon** (3.6a). Settled by CONTRACT-911 (`issued_at`, horizon, `receipt_expired`); the local default is one day. Originally: recommend adopting an `issued_at` on the call, a 30-day
    default retention and a horizon row, so a pruned key can never run twice—noting that this adds
    `issued_at` to `OperationCall` and the HTTP invoke wire. Alternative: keep receipts forever in
    v1 and defer pruning, accepting unbounded growth.
12. **Relationship to Fireweed: one family, two executors.** Recommend sharing the statement
    vocabulary, not the executors, and doing it in stages:
    1. Keep this design, with names aligned to Fireweed (`expect`, `limit`, `assert`, typed
       rejections with the statement index, a request horizon).
    2. Run a spike: write "submit a week, lock its entries, message the short ones" as a Fireweed
       program and list what it lacks (identity and role gating, ledger-gated messages,
       serializable semantics, deferred foreign keys, receipts carrying message IDs).
    3. Then, with the compiler owners, decide whether the worker reply becomes that program, a
       staged message becoming an `insert` into a queue in the same schema (the outbox), and whether
       a Fireweed executor can serve Lakebase. Either way the same-database proof of 4.3 applies.

    Isolation is part of the declared profile, not an implementation detail: Batten's action runs
    `SERIALIZABLE` under an advisory lock, Fireweed runs read-committed with row locks and `assert`.
    A program that is correct under one can race under the other, so the shared vocabulary states
    each executor's isolation level and a program declares the weakest it tolerates. Performance
    differences (Fireweed's unprepared, pipelined statements; Batten's threaded synchronous
    connection) stay implementation details.

    **How to share it (see section 11).** UMF already has a declarative-action vocabulary
    (`umf.actions`, CONTRACT-900/901/904). The shared vocabulary is an extension of that, not a new
    package: a set-selecting effect with `expect`, an events/outbox effect, and an isolation profile.

13. **Effect names and compiler mapping.** The worker reply uses UMF's recipe kinds (`create`, `set`, `delete`) with CONTRACT-912's selector effects, as built. `assert` exists both as an effect (CONTRACT-912, checked in order, after earlier writes) and as declared preconditions (CONTRACT-900, checked against the frozen frames); they are not alternatives and neither replaces the other. The table vocabulary (`insert`, `update`) in this note's examples is the draft's, and UMF's names govern.

14. **Record deterministic rejections.** Settled: UMF defined it (CONTRACT-911) and Batten records
    the table in 3.6a through a savepoint (section 3.6a), and does not record errors. The
    nuance this question carried is resolved by the one message-limit table in 3.5: limits that the
    action's own data decides (messages per action, bytes per action, one payload, header count
    and bytes) are `MESSAGE_LIMIT` and recorded; a resource's `max_pending_bytes` is queue state,
    so it is `backpressure` and not recorded, and the store's own `limit_exceeded` never reaches
    the caller. `stage_sync`'s TP-3 poisoning aborts the current savepoint or transaction rather
    than preventing the host from rolling back to its own savepoint.
15. **Permission revocation versus COMMIT.** Batten's use-time check reads the ledger, then acts, so
    a revocation can land between the check and COMMIT. The ledger is an event log with a head row
    per ledger (`permission_heads`, locked `FOR UPDATE` by appends); grants are folded in the process.
    If the ledger shares the application's database, the host could read the head row `FOR SHARE`
    inside the action transaction so a revocation orders against commit (under `SERIALIZABLE`, a
    concurrent append updating `permission_heads` also raises `40001` cleanly; note
    `batten_guard_runner` would need read access via the administrator linkage step or a
    `SECURITY DEFINER` helper); otherwise the window stays and is documented. Recommend the
    in-transaction read when the ledger is co-located, after checking that the in-process fold can
    be made to honor it. Not verified.

## 10. Prior art: the Fireweed DSL

Fireweed (`7thsense/fireweed`, API-008) is a data plane for queues and tables changed by a typed
program: an ordered list of at most 64 statements (`insert`, `update`, `delete`, `assert`, `claim`,
`settle`, ...) run in one transaction, with later statements seeing earlier ones. Its queues and
tables share one PostgreSQL schema, so "change rows and enqueue work" is one transaction, which is
this note's outbox. What this note takes from it:

| Fireweed | Taken here |
| --- | --- |
| `expect {min, max}` and `limit` on `update`/`delete`, with `expect_unmet` and `limit_exceeded` rejections | Section 3.2 and the codes in 3.5 |
| `assert` as a read-only precondition statement | `assert` effect kind |
| Rejection reports the statement index and reason | `failed: {kind, index}` in 3.5 |
| `request_id` with a fingerprint, replay of the first response, `request_id_conflict` | The receipt binding and `invocation_conflict` (unchanged) |
| `issued_at`, horizon and `request_expired` so pruned ids never run twice | Section 3.6a |
| After `unavailable` or a dropped connection, resend the identical request and let replay decide | Section 4.7 |
| Decl. DDL matching what UMF's `umf.tables` compiler renders (API-009) | A route for the compiler side (question 12) |
| Programs bounded in statements, rows and bytes; `on_limit: step` | Limits in 3.4; stepping is built as CONTRACT-912 defines it (`on_limit: step`, a call `cursor`, a receipt `step`); the 1000-row snapshot cap (question 4) is a separate limit |

What is deliberately not taken: Fireweed runs at read-committed isolation with row locks and retries
deadlocks, while Batten's action runs `SERIALIZABLE` under an advisory lock, so its concurrency
rules do not carry over; and its queues are its own tables, not Batten's messaging store.

## 11. History: what Batten proposed to UMF (umf#198)

This section is history, not a dependency. It records what the Batten work suggested to UMF; UMF has since defined `tx/2`, `sets/1` and `emit/1` (CONTRACT-911 to 913), which cover items 1 to 3 and 5 and receipt retention below, and Batten implements those contracts as written.

### Notes

I read the UMF repository (`DocumentDrivenDX/umf`, docs under `docs/helix/02-design/contracts/`)
after the first draft of this section. UMF **already owns a transactional action vocabulary**, so the
right move is to extend it, not to add a parallel `umf.program`. What exists there (all marked draft
in UMF):

| UMF artifact | What it gives | Relevance |
| --- | --- | --- |
| CONTRACT-900 `umf.actions` 0.1.0 | Action declaration: parameters, preconditions, postconditions, frames (read/write permissions), authorization bindings, `atomicity: single-store`, idempotency, ordered recipe effects `create`, `set`, `delete`, `link`, `unlink` with named bindings to earlier creates | The statement list this note invents already exists as recipe effects; our `effects` array is the compiled form. |
| CONTRACT-901 `umf.actions.tx/1` (+ `rules/1`, `keys/1`, `roles/1`) | One action, one store transaction; caller key and replay; `Committed` with `changes`, `receipt`, `verification`; `indeterminate` for a lost acknowledgement; `lookup`; `preview`; "terminal outcome, business changes and any outbox fact commit together"; typed events are explicitly a separate integration contract | It already specifies atomic commit with an outbox fact, receipts and replay: sections 3.6, 3.7 and 4.7 of this note should be written as an instance of it. |
| CONTRACT-904 `umf.actions.bulk/1` | Jobs of serial atomic batches over a frozen manifest, with per-batch receipts and recovery | The answer for "an action over thousands of rows", where one transaction is too big. Our `where` effect covers the bounded, data-dependent case. |
| CONTRACT-902/903 | Portable action plan and frozen manifest | |
| CONTRACT-907 | Extension-defined object kinds | The mechanism for adding an effect kind without changing core. |

**Gaps this design fills** (what to propose to UMF):

1. **Set-selecting effects.** `tx/1` selects exactly one identity per frame (`maxEntities` is 1; "no
   scans"). "Lock all entries of this week" is a bounded, data-dependent set. Propose a profile
   (working name `umf.actions.sets/1`) where a frame selects up to `limit` entities by a flat equality
   map over declared fields, with `expect {min, max}`, `limit_exceeded` and `expect_unmet` as reserved
   business codes, and `set`/`delete` effects that apply to every selected entity.
2. **A message (events) effect.** `tx/1` mentions an outbox fact but defines no event, topic, payload
   or delivery. Propose an `emit` recipe effect (through CONTRACT-907) naming a declared channel, a
   payload typed by the model, and headers; the executor commits it with the changes. Delivery,
   consumers, acknowledgement and notifications stay outside the transaction, as here. Batten adds
   ledger gating, limits and the same-database proof as host obligations, which UMF should list as
   executor obligations (`atomicity: single-store` already says "cross-store effects refuse").
3. **An isolation and capability profile.** `tx/1` states serialization guarantees without naming a
   level. Executors declare `serializable` or `read_committed`, the effect kinds they support, and
   **how guards are evaluated**: `external-snapshot` (a worker reads a snapshot and returns effects;
   Batten) or `in-database` (predicates and guards run under row locks in the database; Fireweed).
   The distinction matters: an external-snapshot program is safe only under `serializable` (or with a
   per-row version check), while an in-database program is safe at `read_committed`. A program
   declares what it needs; admission refuses a mismatch. Durability tiers (`fire_and_forget`,
   `tracked`, `durable`) and zero-wait reads are Fireweed-specific and belong in a
   `fireweed.durability` extension, not the base.
4. **Naming.** Use UMF's effect kinds (`create`, `set`, `delete`) in the worker reply, or document
   the mapping from `insert`/`update`/`delete`. Batten's current reply uses the table vocabulary's
   names, so this is a decision for the compiler owners (open question 13).
5. **Shared conformance fixtures.** UMF's contracts name qualification witnesses but I did not find a
   language-neutral fixture corpus for executors; propose one (schema, action, request, expected
   result or rejection, resulting state) that Batten's guard executor and Fireweed both run.

**Evaluation timing.** Frozen frames (CONTRACT-900) keep deciding authorization and pre-state
conditions. A `sets/1` selector is evaluated at the point of its own effect, within the declared
access scope, so an earlier effect's writes are visible to it. An ordered `assert` effect stays in
the profile (both exist: the effect checks state after earlier writes, preconditions check the frozen frames) so an
action can check state after a write, for example that the expected number of entries are locked
before it stages a message. In Batten a `where` effect with `expect {min, max}` already asserts its
own count.

**Concurrency guarantee declared at admission.** Isolation level and evaluation mode do not say
whether a zero-match guard is protected from a concurrent insert. A profile declares
`predicate_protection: none | matched_rows | predicate` (the guard covers only rows it matched, or
also new rows matching its predicate). An action that needs `predicate` is refused by an executor
that gives less. Batten declares `predicate`: `SERIALIZABLE` plus the global advisory lock, taken before the
snapshot (4.2), serializes every action writer, and only the guard role writes `app_data`.

**`emit` is defined in `umf.actions`, not only attached by CONTRACT-907.** The extension mechanism
registers the kind, but `umf.actions` itself must recognize and validate the nested effect: the
declared channel, the payload type, headers and the deterministic message ID. A qualified executor
stages the outbox entry on the action's transaction and records the message IDs in the receipt;
delivery starts after commit.

**Caller keys.** `tx/2` lets read-only and self-fenced operations (a lease-only renew, a standalone
token-fenced settle) mark `callerKey: optional` and skip the receipt; creating, setting, deleting and
emitting effects require a key. Batten keeps keys required for every action.

**First shared fixture** (a multi-step scenario, run by both executors):

| Step | Request | Expected |
| --- | --- | --- |
| 1 | State: an open week and one entry. Invoke key `K1`: submit the week, lock its entries (`where`, `expect {2, 2}`), stage `week.submitted` | Recorded rejection `expect_unmet` at the lock effect's index; the week is still open, the entry unlocked, the outbox empty |
| 2 | Add the missing entry. Resend `K1` unchanged with its original `issued_at` | The same rejection and failing index; no state change (replay, not re-run) |
| 3 | Invoke key `K2` | Week submitted, both entries locked, exactly one outbox entry |
| 4 | Resend `K2` | Same result and message ID, still one outbox entry |

Concurrent inserts, permission revocation and failure during COMMIT stay in each executor's native
tests.

**Layering** (adopted from the Fireweed review on umf#198): a **`tx/2`** base carrying the idempotency
envelope (`issued_at`, horizon, binding conflict), confirmed rollback versus `indeterminate`, and the
isolation and evaluation declaration, because single-row hosts need horizon safety too; the
**`umf.actions.sets/1`** profile on top for bounded set mutation, so simple hosts need not implement
it; and **CONTRACT-907 extensions** for `umf.actions.emit` (Batten) and `fireweed.queues` /
`fireweed.durability` (Fireweed).

**Scope of `sets/1` v1.** Selection is a conjunction of equality terms with at least one on a key or
indexed field, reusing the expression language of `umf.actions.rules/1` (CONTRACT-901) as it grows
(ranges, `in`, `is_null` are the first additions) rather than defining a second one. Deferred:
server-side expressions, set add/remove, ordered JSON patches and merge rules, which matter only when
the evaluator is the database instead of a worker. `on_limit: step` (return `matched`, `more`,
`last`; each step a separate transaction and receipt) is optional because it departs from
all-or-nothing. Fixtures are multi-step scenarios (`steps: [{set_now?, request, expect_response,
expect_state?}]`) so replay, fingerprint conflict, horizon expiry and stepping are in the corpus;
concurrency, crash and query-plan checks stay in each executor's own harness. The corpus is
versioned in the UMF repository and each executor pins and runs it in its own CI.

**What does not need proposing:** preconditions with named rejections, the request fingerprint and
replay (`key`, `lookup`, `indeterminate`), receipts, frames and authorization. The `assert` effect
exists beside preconditions (above), as CONTRACT-912 defines it.

**Fireweed** (section 10) lines up with the same vocabulary through `fireweed.space` and API-009.
It adopts the shared vocabulary and keeps its own executor and execution model (zero rows in host
memory, predicates evaluated in the database, index discipline); Batten does not run Fireweed's
executor and Fireweed does not run Batten's worker. The port waits until Batten is functional, as
agreed; the shared fixtures are what it will run then.

**Filed:** [DocumentDrivenDX/umf#198](https://github.com/DocumentDrivenDX/umf/issues/198) proposed
items 1 to 3 and 5, and receipt retention (section 3.6a). UMF answered with CONTRACT-911 to 913;
where its text differs from the proposal above, the contract governs.
