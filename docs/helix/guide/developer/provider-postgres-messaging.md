<!-- provider: batten.postgres.messaging -->
<!-- store: PostgreSQL tables in the store family's schema; claims use FOR UPDATE SKIP LOCKED -->
<!-- evidence: Store tests ran on Lakebase (2026-12-09); the deployed host serving messaging from it has not run on a workspace -->
<!-- helix:publish audience=developer page=provider-postgres-messaging kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-2/9fe0178d9c89547e -->
<!-- helix:source packages/batten-local/src/batten/postgres/messaging/__init__.py sha256:a143207269707047 -->
<!-- helix:source docs/helix/guide/developer/messaging.md sha256:61203a3e9907585c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-007-messaging.md sha256:c7f9ad3eb46ae657 -->

# batten.postgres.messaging

`PostgresMessageStore` is the Databricks provider of `batten.messaging.channels/1`. Several app instances share one queue, and a lease is a deadline in a row, so a crashed instance's work returns when the lease passes.

## Configuration

`PostgresMessageStore(source, scope, *, poll_interval_ms=100, clock=None)`.

- The release declares `messaging` as usual.
- The host document's `batten.postgres.stores` binding lists the `messaging` component. Without it, admission is refused.
- The operator passes `DatabricksBindings.messaging` a `MessagingOperator(codecs, reason_codes, limits)`.
- `stores-migrate` creates the tables.
- At start the host adds the declared resources and subscriptions, and never removes any. A resource provisioned with another mode or subscription set stops the start.

## Minimal example

```python
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.messaging import COMPONENT, PostgresMessageStore

source = ConnectionSource(SourceSettings(conninfo=dsn, schema="batten_store"))
await source.prepare([COMPONENT])
store = PostgresMessageStore(source, "my-app")
```

Call `PostgresMessageStore.maintain(limits)` from a schedule you own; hourly is enough. The call makes expired and exhausted deliveries terminal and deletes messages whose retention has passed. It returns a `MaintenanceReport`.

## Local testing

Run against native PostgreSQL 18 from pgserver (`tests/stores`, `tests/messaging`). The local stand-in for Lakebase's roles and durability is `tests/lakebase/lakebase_fake.py`. [batten.messaging.sqlite](provider-messaging-sqlite.md) is the lighter store for application tests.

## Known limits

- The deployed host serving messaging from this store has not run on a workspace. The store tests covered leases, lapsed-lease redelivery and ack, and did not cover delayed retry.
- A consumer that polls keeps the database awake. Waiting receives back off from 100 ms to 1 s between polls.
- Time is the database's clock. Publishers of one resource take turns on a row lock for one insert.
- The local host does not build this store.
- `transactional_publish` and `stage` are refused as `unsupported`. A prepared app's worker can stage messages into the stores-schema outbox in its own transaction (SD-006).
- No operator redrive, no topology reconciliation and no scheduling across tenants. The in-flight budget is per subscription.
