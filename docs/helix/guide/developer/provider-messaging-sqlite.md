<!-- provider: batten.messaging.sqlite -->
<!-- store: A SQLite file; one writer at a time -->
<!-- evidence: Local tests; single machine -->
<!-- helix:publish audience=developer page=provider-messaging-sqlite kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-1/ad3ec81a06095b56 -->
<!-- helix:source packages/batten/src/batten/messaging/sqlite.py sha256:f40419c85d717fd0 -->
<!-- helix:source docs/helix/guide/developer/messaging.md sha256:61203a3e9907585c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-007-messaging.md sha256:c7f9ad3eb46ae657 -->

# batten.messaging.sqlite

`SqliteMessageStore` is the local provider of `batten.messaging.channels/1`. It keeps durable queues and topics between parts of one app. Publishers and consumers see declared resources, never tables or broker destinations.

## Configuration

`SqliteMessageStore(path, clock=...)` takes the database file. The operator binds it with `MessagingBindingConfig(store, codecs, reason_codes, limits)`.

| Argument | Meaning |
|---|---|
| `codecs` | One codec per declared profile. `JsonUtf8Codec` is the only codec |
| `reason_codes` | The reasons a consumer may give when it rejects a message |
| `Limits` | Bounds for leases held at once and for retention |

`Limits.max_inflight_per_owner` defaults to 1000. `Limits.dedup_ms` sets how long a repeated `message_id` is recognised. `Limits.terminal_retention_ms` defaults to 30 days and is never shorter than `recovery_ms`. The application declares each resource, its `mode` (`queue` or `topic`), its subscriptions, profiles, operations and features.

## Minimal example

```python
from batten.capabilities import MessagingBindingConfig
from batten.messaging import Limits
from batten.messaging.codecs import JsonUtf8Codec
from batten.messaging.sqlite import SqliteMessageStore

MessagingBindingConfig(SqliteMessageStore(path), {"review-json-v1": JsonUtf8Codec()},
                       frozenset({"bad-input"}), Limits())
```

A consumer then receives and settles deliveries:

```python
work = for_resource(context, "reviews").subscription("work")
for delivery in await work.receive(limit=10, wait_ms=2000, visibility_ms=30_000):
    await work.ack(delivery.receipt)
```

## Local testing

This store is the stand-in for [batten.postgres.messaging](provider-postgres-messaging.md). Tests are in `tests/messaging`. A delivery whose lease lapses returns to the queue, which a test can show with a short `visibility_ms`.

## Known limits

- It runs on one machine with one writer at a time.
- Every provider refuses `transactional_publish` and `stage` as `unsupported`.
- The one codec is UTF-8 JSON with no UMF schema validation.
- There is no operator redrive of rejected or exhausted messages and no host-owned consumer loop.
- Duplicate-publish detection lasts `Limits.dedup_ms`, which defaults to 24 hours and may not exceed `message_retention_ms` (7 days).
