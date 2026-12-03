# Messaging

`batten.messaging` implements `batten.messaging.channels/1`
([CONTRACT-007](../../02-design/contracts/CONTRACT-007-messaging.md)): durable queues and
topics between parts of one app. Publishers and consumers see declared resources, never
tables or broker destinations.

## Declare

```python
settings = {"messaging": [
    {"interface": "batten.messaging.channels/1", "resource": "reviews", "mode": "queue",
     "subscriptions": ["work"], "profiles": ["review-json-v1"],
     "operations": ["publish", "lookup", "receive", "ack", "retry", "reject", "extend"],
     "features": ["idempotent_publish", "delayed_retry", "extend_visibility"]},
    {"interface": "batten.messaging.channels/1", "resource": "events", "mode": "topic",
     "subscriptions": ["audit", "email"], "profiles": ["review-json-v1"],
     "operations": ["publish", "receive", "ack"], "features": ["fanout"]},
]}
```

A queue has the one subscription `work`; its consumers compete. A topic delivers every
message to each declared subscription. Only declared operations work; the rest raise
`denied`.

The operator binds a store, a codec per profile and the allowed reject reasons:

```python
from batten.capabilities import MessagingBindingConfig
from batten.messaging import Limits
from batten.messaging.codecs import JsonUtf8Codec
from batten.messaging.sqlite import SqliteMessageStore

MessagingBindingConfig(SqliteMessageStore(path), {"review-json-v1": JsonUtf8Codec()},
                       frozenset({"bad-input"}), Limits())
```

A host that cannot meet a declared feature or profile refuses admission with `unsupported`.

## Use

```python
from batten.messaging import OutgoingMessage, for_resource, payloads

reviews = for_resource(context, "reviews")
body = await payloads(context).encode("review-json-v1", {"doc": "memo-7"})
await reviews.publish(OutgoingMessage("memo-7", body, correlation_id="req-1"))

work = reviews.subscription("work")
for delivery in await work.receive(limit=10, wait_ms=2000, visibility_ms=30_000):
    value = await payloads(context).decode(delivery.message.payload)
    await work.ack(delivery.receipt)          # or retry(receipt, delay_ms=..., reason=...),
                                              # reject(receipt, reason=...), extend(receipt, visibility_ms=...)
```

Publishing the same `message_id` with the same body returns the first receipt with
`deduplicated=True`; a different body raises `id_conflict`. A delivery is leased for
`visibility_ms`; if it is not settled in time it returns to the queue, and the old receipt
then raises `lease_lost`. Repeating a settlement returns the original result; a different
one raises `settlement_conflict`. After `max_attempts` a message is exhausted. `extend` never
shortens a lease and cannot pass `max_claim_lifetime_ms`.

Audit records carry the operation `messaging:<verb>:<resource>` and its outcome, never
payloads, headers or receipts.

## Not built

The PostgreSQL provider, `transactional_publish` and `stage`, operator redrive, topology
reconciliation, per-owner fairness, a host-owned consumer loop and UMF-qualified payloads.
