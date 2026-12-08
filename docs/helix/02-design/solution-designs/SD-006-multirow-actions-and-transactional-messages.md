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
---

# SD-006: Multi-row actions and transactional messages

**Status**: PROPOSED, for review. Nothing here is built. No schema, code or contract text
changes in this pull request except the two pointers to this note. Do not describe any of it as
supported.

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
  H->>P: BEGIN SERIALIZABLE, SET ROLE guard, advisory lock
  H->>P: SELECT receipt WHERE key
  alt receipt exists, same binding
    P-->>H: stored result (outcome, effects, message ids)
    H-->>B: recovered result, nothing re-applied
  else no receipt
    H->>P: read snapshot rows
    H->>W: stdin: identity, operation, inputs, records
    W-->>H: outcome, effects[ ], messages[ ]
    H->>H: validate shape and limits, derive message ids
    H->>L: check messaging:stage:RESOURCE for each resource
    alt worker refused (ok=false) or any check fails
      H->>P: ROLLBACK
      H-->>B: denied or business code, no receipt of effects
    else
      loop effects in order
        H->>P: INSERT / UPDATE / DELETE exactly one row
      end
      loop messages in order
        H->>P: stage: message + deliveries into outbox tables
      end
      H->>P: SET CONSTRAINTS ALL IMMEDIATE, INSERT receipt
      alt any statement fails
        H->>P: ROLLBACK
        H-->>B: precondition_failed or unavailable, nothing visible
      else COMMIT succeeds
        P-->>H: committed
        H-->>B: succeeded (applied)
      else COMMIT outcome unknown
        H-->>B: uncertain, retry with the same key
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
| Worker refuses (`ok:false`) but the reply still carries effects or messages | host, shape check | `unavailable` / `effects_rejected` | rolled back |
| Worker refuses cleanly (`ok:false`, no effects, no messages) | host | `precondition_failed` or `denied` with the worker's business code (unchanged) | rolled back; receipt of the rejection recorded as today |
| Reply malformed, over a limit, repeats a row, names an undeclared record, field or resource | host, before any SQL | `unavailable` / `effects_rejected` (reason class in audit, not in the reply) | rolled back |
| Messaging resource not granted, revoked, expired | permission gate | `denied` / `permission_denied` (or `permission_revoked`, `permission_expired`) | rolled back; no effects applied |
| Operator limit (count, bytes, window, pending bytes) exceeded on stage | store | `precondition_failed` / `MESSAGE_LIMIT` | whole action rolled back |
| An effect hits a missing row (0 rows) | host | `unavailable` / `effects_rejected` (a worker bug under the lock) | whole action rolled back |
| An effect's row count is outside its `expect`, or a `where` exceeds `limit` | host | `precondition_failed` / `expect_unmet` or `limit_exceeded`, with the failing index | whole action rolled back |
| Foreign key or unique violation on any effect | PostgreSQL | `precondition_failed` / `FOREIGN_KEY` or `DUPLICATE_KEY` (unchanged codes) | whole action rolled back |
| Serialization failure or lock timeout | PostgreSQL | `unavailable` / `provider_unconfirmed`; safe to retry with the same key | rolled back |
| Failure before COMMIT was sent (any of the above) | host | status chosen as above, never `uncertain` | rolled back |
| Failure or lost connection during COMMIT | host | `uncertain` / `provider_unconfirmed`; retry with the same key | unknown: either all committed or none |
| Retry after a committed action | receipt | `succeeded`, `status: recovered`, same message ids | unchanged |
| Same key, different identity, operation or inputs | receipt | `invalid` / `invocation_conflict` (unchanged) | unchanged |
| `observe` phase, receipt present | receipt | `recovered` result, including message ids | unchanged |
| `observe` phase, no receipt | receipt | `uncertain` / `outcome_not_observed` (unchanged). The action never runs in `observe`. | unchanged |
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
`effects` entries keep today's shape and meaning (`record`, `kind`, `key` for update and delete,
`values` for insert and update). A reply without `messages` means none, so a profile `/1` worker
reply (zero or one effect) is a valid profile `/2` reply. Compatibility is carried by the profile
ID, not by sniffing the reply: an older host that does not know `/2` refuses the bundle at
admission rather than failing an action at run time.

### 3.2 Per-effect rules

| Kind | Required fields | Rows changed | Notes |
| --- | --- | --- | --- |
| `insert` | `record`, `values` (all non-null columns without defaults) | exactly 1 | Primary key is in `values`. |
| `update` | `record`, `values`, and `key` or `where` | `key`: exactly 1; `where`: bounded by `expect` | `values` may not contain the key. Column set must be a subset of the record's fields. |
| `delete` | `record`, and `key` or `where` | `key`: exactly 1; `where`: bounded by `expect` | |
| `assert` | `record`, `expect`, and `key` or `where` | none (reads) | Checks a precondition with no write. Failing it rejects the action. |

**Addressing.** `key` names one row. `where` is a map of declared-field equality tests
(`{"week": "w-2026-14-ana", "locked": false}`, all ANDed), never an expression, so every
statement stays host-built from validated identifiers and bound values. A `where` effect MUST carry
`expect: {"min": m, "max": n}`, MUST include a top-level conjunctive access term (`eq`, `in` or `contains` inside the top-level AND) on the record's key or an indexed field (an `or`, a `!=` or an unindexed equality would scan the table under the lock; the prepared declaration lists the indexed fields); ranges may narrow an access term but cannot stand alone, and may carry `limit` (default 1000, ceiling 1000); the host locks at
most `limit + 1` matching rows, rejects with `limit_exceeded` if more match, and rejects with
`expect_unmet` if the count is outside `expect`. A `key` effect defaults to `expect: {1, 1}` and may
state `{0, 1}` to allow a missing row. (This borrows the `expect` and `limit` rules of the Fireweed
DSL, section 10.)

Zero rows where `expect` requires one, or more rows than `expect` allows, is a failed action, not a
no-op. A `where` effect lets "lock all of this week's entries" be one effect instead of one per key;
the worker may still list keys when it wants an exact set. The worker's snapshot cannot change
before apply (advisory lock and `SERIALIZABLE`), so a count that differs from what the worker read
indicates a worker bug and is reported as `expect_unmet`, which is a `precondition_failed`, not an
infrastructure error.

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
  `FOREIGN_KEY`, not to an unknown commit. Non-deferrable constraints are checked per statement as
  today.
- Unique constraints are checked per statement; the array order decides (delete before insert of a
  value another row holds).

### 3.4 Limits

| Limit | Default | Hard ceiling | Source |
| --- | --- | --- | --- |
| Effects per action | 100 | 500 | `prepared.json` per action (`maxEffects`), clamped by the operator |
| Reply bytes (outcome, effects, messages) | 4 MiB | 4 MiB | unchanged `_MAX_MESSAGE` |
| Input bytes (snapshot and inputs) | 4 MiB | 4 MiB | unchanged |
| Rows matched by one `where` effect (`limit`) | 1000 | 1000 | per effect, `limit_exceeded` beyond |
| Rows per table in the snapshot | 1000 | 1000 | unchanged; see open question 4 |
| Worker time, statement time | 20 s | 20 s | unchanged; the whole action must fit |

Over a limit the whole reply is rejected before SQL with `effects_rejected`.

### 3.5 Codes

New business codes are minimal because most failures are already typed:

| Code | Status | Meaning |
| --- | --- | --- |
| `effects_rejected` | `unavailable` | The worker's reply broke a rule (shape, limit, duplicate row, wrong count, unknown record or field). A bug in the trusted worker or its preparation, never the caller's fault. Rolled back; safe to retry with the same key. |
| `MESSAGE_LIMIT` | `precondition_failed` | An operator messaging limit (count, bytes, window, pending bytes) stopped a stage. The caller may retry later. |
| `expect_unmet`, `limit_exceeded` | `precondition_failed` | An effect's row count was outside its `expect`, or a `where` matched more than `limit`. |
| `FOREIGN_KEY`, `DUPLICATE_KEY` | `precondition_failed` | Unchanged; now can come from any effect. |
| `permission_denied`, `permission_revoked`, `permission_expired` | `denied` | A message resource's grant failed at use (existing ledger codes). |
| `provider_unconfirmed` | `uncertain` or `unavailable` | `uncertain` only when COMMIT's result is unknown; any earlier driver failure is `unavailable`. |

This changes today's behaviour in one way: errors before COMMIT is sent stop reporting `uncertain`.
That is a correction, since they are certain rollbacks, and callers already retry both statuses with
the same key.

Every rejection names the failing item. The result carries `failed: {"kind": "effect" | "message", "index": n}` (the position in the reply array) beside the code, so an author can find the statement without reading logs. The index is not stored in the receipt of a rolled-back action (there is none).

A partial failure has no business code of its own: the transaction rolls back every effect and
message, and the code names the first thing that failed.

### 3.6 Receipt and replay

`batten_guard.receipts` keeps its columns (`key`, `binding`, `result jsonb`). Profile `/2` stores an
envelope instead of the bare outcome:

```json
{ "v": 2, "outcome": { "ok": true, "...": "..." },
  "effects": 4,
  "messages": [ { "resource": "timesheet-events", "id": "m-3f0a...c1" } ] }
```

The envelope records what was applied (counts, not row values, so the receipt table stays small and
holds no data the app tables do not already hold) and the staged message IDs. Replay returns
`outcome` plus the message list with `status: recovered` and applies nothing. The binding hash is
unchanged (identity, operation, inputs), so one receipt covers the whole action. A profile `/2`
store is a fresh installation (the guard never migrates), so no old-shape receipt is read.

### 3.6a Receipt retention

Replay only works while the receipt exists. A pruned receipt would let an old retry run the action
a second time. The Fireweed DSL closes that with an `issued_at` on each request and a per-space
horizon (section 10). Proposed for `/2`, with all four invariants together:

1. **`issued_at`** is strict UTC RFC 3339, minted by the caller and resent unchanged on every retry;
   it is part of the binding. Relative strings (`"now"`, bare dates) are refused, because accepting
   `"now"` would defeat the horizon.
2. **Future skew:** `issued_at` more than 5 minutes ahead of the store clock is `invalid`.
3. **Persisted monotonic horizon.** Receipts are retained for an operator-set period (default 30
   days). A prune first advances the horizon row to `now - retention`; a key whose `issued_at` is
   before `max(horizon, now - retention)` is refused with `receipt_expired` and never re-run, even
   after a clock rewind. The store clock (database time) is the one authority for `now`, `issued_at`
   checks and expiry.
4. **Deterministic rejections are recorded; errors are not.** The host runs the effects and staged
   messages inside a savepoint. A deterministic rejection against committed data rolls back to the
   savepoint, writes a receipt holding the rejection code and the failing index (no effects, no
   message IDs) and commits; a retry of the key replays it identically, even if the conflicting
   row has since changed, and a caller that wants to try again uses a new key.

   | Recorded rejection | Unrecorded error (roll back everything, no receipt) |
   | --- | --- |
   | worker refusal, `DUPLICATE_KEY`, `FOREIGN_KEY`, `expect_unmet`, `limit_exceeded`, `MESSAGE_LIMIT` | `invalid`, `permission_denied`/`revoked`/`expired`, `receipt_expired`, `invocation_conflict` |
   | | serialization failure, lock timeout, `unavailable`, `effects_rejected` (worker bug), unknown COMMIT (`uncertain`) |

   Confirmed rollback is reported as rollback and an unknown COMMIT as `uncertain`, never mixed.

This needs the host to carry `issued_at` with the call (open question 11). Version 1 of the guard
never prunes. Read-only operations (`snapshot`, `observe`) carry no key and write no receipt, as
today; a profile may mark other self-fenced operations caller-key-optional, but every action that
creates rows or stages messages needs a key.

### 3.7 `observe`

`observe` stays a read-only transaction that never runs the worker. With a receipt it returns the
recovered result including message IDs; without one it returns `uncertain` /
`outcome_not_observed`. Because messages commit with the receipt, one receipt lookup answers
"did the action and its messages happen"; the caller does not need `lookup`.

## 4. Part 2: messages in the same transaction

### 4.1 Worker reply `messages`

Each message: `resource` (a messaging requirement ID declared by the application), `payload`
(`profile` plus a JSON `value`), optional `headers`, optional `correlation_id`. The worker does
**not** choose `message_id` or `causation_id`: the host sets

```
message_id   = "m-" + hex(sha256(receipt_key, ordinal))[:32]    # matches the ID pattern
causation_id = "a-" + hex(sha256(receipt_key))[:32]
```

so IDs are deterministic from the invocation key and a stranger's worker output cannot collide with
another action's IDs. The same key always derives the same IDs, which is what makes `lookup` and
recovery work. The host encodes `value` with the requirement's configured codec (today the UTF-8
JSON codec) and validates headers with the same checks `Messaging.validate` runs for `publish`.

### 4.2 Store entry point

The portable contract already fixes the vocabulary; this proposal supplies the provider side.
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

class StageIssuer:
    """Built once at admission; proves a connection reaches the store's database."""
    def __init__(self, store: "PostgresMessageStore") -> None: ...
    def open(self, connection: psycopg.Connection[Any], *, actor: str,
             timeout_s: float) -> PostgresTransaction: ...

class PostgresMessageStore:
    # existing: publish, lookup, receive, settle, extend
    def stage_sync(
        self,
        transaction: PostgresTransaction,
        requirement: Requirement,
        message: OutgoingMessage,
        publisher: str,
        limits: Limits,
        stage_limits: "StageLimits",
    ) -> StagedPublication: ...

    def staged_receipt(
        self, transaction: PostgresTransaction, requirement: Requirement, message_id: str
    ) -> PublicationReceipt | None: ...   # same-transaction lookup for duplicate resolution

@dataclass(frozen=True)
class StageLimits:
    max_messages_per_action: int = 100       # ceiling 500
    max_bytes_per_action: int = 1_048_576    # sum of encoded payloads, ceiling 4 MiB
    max_messages_per_window: int = 1000      # per publisher and resource
    window_ms: int = 60_000
```

`stage_sync` is synchronous because the action adapter runs its transaction on a worker thread with
a synchronous psycopg connection (`settled`), while the store's `publish` is async on its own
connection. The SQL is written once: the statements in `publish` (insert message, lock resource
row, pending-bytes sum, insert deliveries) move into a function returning the statement list so
`publish` (async cursor) and `stage_sync` (sync cursor) run the same text.

What `stage_sync` does, in the action's transaction and on its connection:

1. Verify `transaction` came from this store's issuer and has not expired; verify the connection is
   the one `open` saw and still in a transaction.
2. Re-run the publish checks the async path runs: id/headers/payload size limits, the pending-byte
   cap under `SELECT ... FOR UPDATE` of the resource row (resources are locked in sorted order, and
   the advisory lock already serializes actions, so no deadlock), topology digest match
   (`binding_changed`), subscription count match.
3. Insert the message with `ON CONFLICT DO NOTHING`; on conflict compare digests in the same
   transaction: same digest returns the same `StagedPublication` and adds no deliveries; a different
   digest raises `id_conflict`.
4. Apply `StageLimits` (count/bytes per action are checked by the host before SQL; the per-window
   count is `SELECT count(*) FROM messaging_messages WHERE publisher = %s AND resource = %s AND
   accepted_at > now() - window`, exact under the advisory lock).
5. Insert one `ready` delivery per subscription.

Any failure raises `MessagingError` and the host rolls back the whole transaction. `stage_sync`
never commits, never opens a connection, and never swallows an error, so a failed stage cannot leave
the action half-applied.

### 4.3 Same database

PostgreSQL has no cross-database transactions, so the host must prove the outbox tables live in the
action's database; "two connections to one database" and "single-store" declarations stay
insufficient, as CONTRACT-007 says. The host decides it, at admission, by a shared installation
nonce:

1. Provisioning (administrator, separate maintenance) writes one random `messaging_nonce` into
   `batten_guard.installation` and into a one-row `{schema}.messaging_installation` in the same
   administrator transaction, and grants the guard role read access to the first.
2. `StageIssuer` is built only if the action connection reads `batten_guard.installation.messaging_nonce`
   and the store's own connection source reads the same value from `messaging_installation`, and the
   store's `prepare` topology check passes on both.
3. Otherwise the host does not build an issuer, `transactional_publish` is refused as `unsupported`
   in assessment, and an application whose actions declare `messages` fails admission. It never
   falls back to publishing after commit.

| Host | Messaging store | Result |
| --- | --- | --- |
| Databricks | PostgreSQL store from the stores binding (same Lakebase database as `app_data`) | Supported, once provisioned with the nonce. Needs qualification on a workspace (direct sessions, scale to zero). |
| Local, PostgreSQL profile | `PostgresMessageStore` opted in, same pgserver database | Supported. |
| Local, default | SQLite file (a different file) | Refused at admission with `unsupported`. The author can still publish from a hook after commit (not atomic). |

### 4.4 Permissions and operator limits

CONTRACT-027 has no runtime prompts: an application can only use what its deployed manifest asked
for and an operator approved. So:

- An action's messages target only resources named in that action's declaration
  (`prepared.json`, section 7) and in the application's `messaging` requirements, which must list
  `transactional_publish`, `idempotent_publish` and the `stage` operation. A worker naming any other
  resource is `effects_rejected`.
- The existing request kind `messaging/resource` is reused. At use, before any SQL for the first
  message, the host asks the ledger for `messaging:stage:<resource>` once per distinct resource.
  Denial, revocation or expiry rolls back and returns the ledger code. `stage` is a distinct
  operation so an operator can grant `publish` outside actions and `stage` for actions separately;
  an approval of one does not imply the other.
- The check is made in the event loop (the ledger is async) while the transaction thread waits; the
  host passes a callback into the thread. A grant revoked between the check and COMMIT is the same
  tiny window every capability has today (use-time check, then act).
- Operator limits: `StageLimits` above, the existing `Limits.max_payload_bytes`, `max_headers`,
  `max_header_bytes`, `max_pending_bytes`, and the per-window count. Defaults are conservative and
  an operator can only lower the ceilings in section 3.4. A rate window is computed from
  `messaging_messages` itself, so it needs no new table (open question 3).
- Each staged message is audited as a `messaging:stage:<resource>` use with the action's key; the
  commit result is the action's own audit.

### 4.5 Guard-role grants

`batten_guard_runner` currently has no access to the messaging schema. Minimum proposed grants,
issued by the provisioning administrator:

| Object | Privilege | Why |
| --- | --- | --- |
| schema `{messaging}` | USAGE | |
| `messaging_resources` | SELECT; UPDATE on `topology` only | `FOR UPDATE` requires an UPDATE privilege; a column grant keeps the role from touching anything else |
| `messaging_subscriptions` | SELECT | fan-out list |
| `messaging_messages` | SELECT, INSERT | stage and same-transaction duplicate check |
| `messaging_deliveries` | SELECT, INSERT | one `ready` row per subscription |
| `messaging_installation` | SELECT | nonce check |

No UPDATE or DELETE on messages or deliveries, so an action can add work but not settle, rewrite or
erase it. The role is reachable only through host-built SQL, never through worker output, so the
column grant on `topology` is not an injection surface. The alternative, a `SECURITY DEFINER`
`stage_publication` function with no table grants, is stronger and costs moving the publish SQL into
the database (open question 5).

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
to one resource serialize on it. Under `SERIALIZABLE` with the advisory lock that is already true;
an executor at a weaker isolation level must keep that lock and accept the contention.

### 4.7 Uncertainty and failure

- A failure before COMMIT is a certain rollback: no rows, no receipt, no messages. Status
  `unavailable` or the business code in the table; retry with the same key.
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
> receipt covers the whole action, so replay with the same key re-applies nothing. Each row change
> changes exactly one row; two changes of the same record and key are refused; counts and byte sizes
> are bounded by the prepared declaration and the operator. A reply that breaks any rule is rejected
> whole. The worker cannot select a table outside its declaration, a messaging resource outside its
> action's declaration, a message ID, or a database principal. Profile `/1` keeps its zero-or-one
> effect rule.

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

New conformance cases, replacing "refused" with:

| ID | Case | Expectation |
| --- | --- | --- |
| TP-1 | Stage then commit | Message and every delivery visible after commit, not before; a consumer in another connection does not see them mid-transaction. |
| TP-2 | Stage then rollback | No message, no delivery, no `lookup` result. |
| TP-3 | Stage fails on a limit, then the unit of work continues | Caller must roll back; the provider poisons the transaction and refuses further statements. |
| TP-4 | Repeat `stage` of the same ID in one transaction | Same `StagedPublication`; one set of deliveries. |
| TP-5 | Same ID, different content | `id_conflict`; rollback. |
| TP-6 | Foreign context (another store's, expired, another connection, another actor) | `denied`; nothing written. |
| TP-7 | Different database or SQLite store | Assessment refuses `transactional_publish` with `unsupported`. |
| TP-8 | Commit outcome unknown, retry with the same key | At most one message; `lookup` finds it iff the action committed. |
| TP-9 | Ungranted, revoked or expired `stage` | Ledger code, nothing written, rest of the transaction unaffected until the host rolls back. |
| TP-10 | Standalone `publish` while another transaction is open | Never joins it. |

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
    "effect": {
      "oneOf": [
        { "properties": { "kind": { "const": "insert" } },
          "required": ["record", "kind", "values"] },
        { "properties": { "kind": { "const": "update" } },
          "required": ["record", "kind", "values"],
          "anyOf": [ { "required": ["key"] }, { "required": ["where", "expect"] } ] },
        { "properties": { "kind": { "const": "delete" } },
          "required": ["record", "kind"],
          "anyOf": [ { "required": ["key"] }, { "required": ["where", "expect"] } ] },
        { "properties": { "kind": { "const": "assert" } },
          "required": ["record", "kind", "expect"],
          "anyOf": [ { "required": ["key"] }, { "required": ["where"] } ] }
      ],
      "properties": {
        "record": { "$ref": "#/$defs/id" },
        "kind":   { "enum": ["insert", "update", "delete", "assert"] },
        "key":    { "type": ["string", "number"] },
        "where":  { "type": "object", "minProperties": 1,
                    "additionalProperties": { "type": ["string", "number", "boolean", "null"] } },
        "expect": { "type": "object", "properties": {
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
          "properties": { "profile": { "type": "string" }, "value": {} },
          "additionalProperties": false
        },
        "headers": { "type": "object", "additionalProperties": { "type": "string" } },
        "correlation_id": { "$ref": "#/$defs/id" }
      },
      "additionalProperties": false
    }
  }
}
```

The schema checks shape only. Record names, field lists, key types, `maxEffects`, resource
membership, duplicate `(record, key)` and byte sizes are checked by the host against the prepared
declaration, because they depend on the app.

### 6.2 `prepared.json` additions (diff against profile `/1`)

```diff
-  "profile": "umf.app.local-postgres/1",
+  "profile": "umf.app.local-postgres/2",
   "operations": ["submit_week", "merge_entries", "remind_short_weeks"],
+  "actions": {
+    "submit_week": {
+      "reads":    ["week", "entry"],
+      "writes":   ["week", "entry"],
+      "maxEffects": 200,
+      "messages": { "resources": ["timesheet-events"], "max": 5 }
+    },
+    "remind_short_weeks": {
+      "reads":    ["week", "person"],
+      "writes":   [],
+      "maxEffects": 0,
+      "messages": { "resources": ["reminders"], "max": 200 }
+    }
+  },
```

The `bundle.schema.json` manifest does not change: the manifest pins digests of `prepared.json` and
`worker.mjs`, and the new capability lives inside those pinned files and the profile ID.

## 7. What the compiler must emit

The UMF compiler is a separate repository and is not edited here. For profile `/2`:

1. `prepared.json` `profile` is `umf.app.local-postgres/2` and carries the `actions` map above
   (`reads`, `writes`, `maxEffects`, `messages`). Every field the worker may write is already in the
   record field list; `writes` narrows it per action.
2. `worker.mjs` prints exactly the reply of 6.1: `{"outcome", "effects": [...], "messages": [...]}`,
   always both arrays (empty when none), `outcome.ok === false` implies both empty.
3. Effects are keyed by primary key, one per row, never two for one `(record, key)`, and listed in an
   order valid for non-deferrable constraints; foreign keys in the generated DDL SHOULD be
   `DEFERRABLE INITIALLY DEFERRED`.
4. `messages` carry `resource`, `payload.profile`, `payload.value`, optional `headers` and
   `correlation_id`; the worker never produces IDs.
5. The worker stays deterministic in its inputs (the host re-runs it on retry and only the receipt
   decides what happened). It must not call the network or read the clock beyond the `now` the host
   passes.
6. `where`/`expect`/`limit` and `assert` effects are optional; a worker that lists every key keeps
   working. `where` is a flat equality map over declared fields.
7. `reads` lets the host snapshot only those tables, which also shrinks the 4 MiB input.

## 8. Implementation outline (after approval; not part of this PR)

1. `worker-reply.schema.json`, `prepared.json` schema and profile `/2` admission; reject mismatched
   profile/host.
2. `AppWorkerPostgres._write`: validate, authorize, apply effects, stage messages, receipt envelope,
   `SET CONSTRAINTS ALL IMMEDIATE`, status refinements. `HostedWorkerPostgres` inherits.
3. `PostgresMessageStore.stage_sync`, `StageIssuer`, `PostgresTransaction`, shared statement text,
   messaging component migration 2 (installation nonce, grants), guard grants at provisioning.
4. Host composition: build the issuer when the nonce matches; refuse otherwise; `stage` operation in
   requirements; permission key `messaging:stage:<resource>`.
5. Tests on native PostgreSQL (nightly): TP-1..TP-10, commit-unknown by killing the connection,
   action rollback with FK failure mid-list, replay returning message IDs. Nothing on Databricks
   until qualified.

## 9. Open questions

1. **Same row twice in one reply.** (Fireweed lets later statements see earlier ones and allows it.) Recommend: reject in v1 (section 3.3). Relaxing later is
   compatible; tightening later is not.
2. **One transaction for the whole action, or per-effect-group partial success?** Recommend all or
   nothing; the author's examples (lock entries, merge) are inherently all-or-nothing.
3. **Rate limit for staged messages.** Recommend the per-publisher, per-resource window computed
   from `messaging_messages` (section 4.2). Alternative: no rate limit in v1, only count, bytes and
   pending bytes. The ledger has no use counter today.
4. **Snapshot cap of 1000 rows per table.** (`where` effects remove the need to list keys but not the need to read them.) "Message everyone whose week is short" fails once a
   table passes 1000. Recommend: keep 1000 in v1, snapshot only `reads` tables, and make a larger or
   filtered snapshot a separate design (a worker protocol change, owned with the compiler).
5. **Guard-role access to messaging tables.** Recommend direct minimal grants (4.5), because one SQL
   path serves `publish` and `stage`. Alternative: a `SECURITY DEFINER` stage function, stronger, at
   the cost of PL/pgSQL for the publish logic.
6. **Stage as its own permission operation.** Recommend yes (`messaging:stage:<resource>`), so
   granting publish does not let an action write the outbox.
7. **Receipt envelope instead of a new table.** Recommend the envelope (3.6), for a fresh `/2`
   installation only. Alternative: a `batten_guard.action_messages` table.
8. **Status of pre-COMMIT failures.** Recommend `unavailable` (not `uncertain`) for failures known to
   have rolled back, and keep `uncertain` for an unknown COMMIT. This is a behaviour change for
   profile `/1` if applied there; recommend applying it to `/2` only.
9. **Compiler side.** Someone must own the UMF change (reply shape, `actions` map, deferrable FKs)
   in lockstep with this design, and decide whether the Studio author writes `messages` declaratively
   (a table action vocabulary) or through the vocabulary's own action syntax.
10. **Databricks qualification.** Same-database atomicity on Lakebase needs a run on a real
    workspace before it may be called supported. Recommend a probe that stages, kills the session
    mid-COMMIT and checks the receipt.
11. **Receipt retention and horizon** (3.6a). Recommend adopting an `issued_at` on the call, a 30-day
    default retention and a horizon row, so a pruned key can never run twice. Alternative: keep
    receipts forever in v1 and defer pruning, accepting unbounded growth.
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

13. **Effect names and compiler mapping.** Recommend the worker reply adopt UMF's recipe kinds (`create`, `set`, `delete`) and move `assert` into declared preconditions, so there is one vocabulary from the action declaration to the worker. Decide with the compiler owners; the current names (`insert`, `update`) stay until then.

14. **Record deterministic rejections.** Settled by the umf#198 review: record the table in 3.6a,
    do not record errors. Recommended for `/2`; it needs the savepoint structure in 3.6a.
15. **Permission revocation versus COMMIT.** Batten's use-time check reads the ledger, then acts, so
    a revocation can land between the check and COMMIT. The ledger is an event log with a head row
    per ledger (`permission_heads`, locked `FOR UPDATE` by appends); grants are folded in the process.
    If the ledger shares the application's database, the host could read the head row `FOR SHARE`
    inside the action transaction so a revocation orders against commit; otherwise the window stays
    and is documented. Recommend the in-transaction read when the ledger is co-located, after
    checking that the in-process fold can be made to honor it. Not verified.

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
| Programs bounded in statements, rows and bytes; `on_limit: step` | Limits in 3.4; `step` is not adopted (question 4) |

What is deliberately not taken: Fireweed runs at read-committed isolation with row locks and retries
deadlocks, while Batten's action runs `SERIALIZABLE` under an advisory lock, so its concurrency
rules do not carry over; and its queues are its own tables, not Batten's messaging store.

## 11. Defining the shared vocabulary in UMF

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
the profile (this supersedes the earlier note that `assert` becomes a precondition: both exist) so an
action can check state after a write, for example that the expected number of entries are locked
before it stages a message. In Batten a `where` effect with `expect {min, max}` already asserts its
own count.

**Concurrency guarantee declared at admission.** Isolation level and evaluation mode do not say
whether a zero-match guard is protected from a concurrent insert. A profile declares
`predicate_protection: none | matched_rows | predicate` (the guard covers only rows it matched, or
also new rows matching its predicate). An action that needs `predicate` is refused by an executor
that gives less. Batten declares `predicate`: `SERIALIZABLE` plus the global advisory lock serializes
every action writer, and only the guard role writes `app_data`.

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

**What does not need proposing:** `assert` (UMF has preconditions with named rejections), the
request fingerprint and replay (`key`, `lookup`, `indeterminate`), receipts, frames and
authorization. Our `assert` effect kind should become a precondition in the action declaration; this
note keeps it only until the compiler mapping is settled.

**Fireweed** (section 10) lines up with the same vocabulary through `fireweed.space` and API-009.
It adopts the shared vocabulary and keeps its own executor and execution model (zero rows in host
memory, predicates evaluated in the database, index discipline); Batten does not run Fireweed's
executor and Fireweed does not run Batten's worker. The port waits until Batten is functional, as
agreed; the shared fixtures are what it will run then.

**Filed:** [DocumentDrivenDX/umf#198](https://github.com/DocumentDrivenDX/umf/issues/198) proposes
items 1 to 3 and 5, and receipt retention (section 3.6a). Contract text follows once UMF agrees the
direction.
