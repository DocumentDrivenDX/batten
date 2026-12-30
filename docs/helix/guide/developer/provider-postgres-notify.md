<!-- provider: batten.postgres.notify -->
<!-- store: The PostgreSQL send ledger, in the store family's schema -->
<!-- evidence: Store tests ran on Lakebase (2026-12-09); the host admitting channels over it ran as an App on the dev workspace -->
<!-- helix:publish audience=developer page=provider-postgres-notify kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-2/6f39b77c6049a933 -->
<!-- helix:source packages/batten-local/src/batten/postgres/notify.py sha256:4e46870f97fafa47 -->
<!-- helix:source docs/helix/guide/developer/notifications.md sha256:41e7a7eefd5c1642 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-022-notifications.md sha256:484b150833cde087 -->

# batten.postgres.notify

`PostgresSendLedger` keeps the idempotency keys and rate windows of `batten.notify/1` in PostgreSQL, so keys survive a restart and
instances share ceilings. The Databricks host admits notification channels only over this ledger.

## Configuration

`PostgresSendLedger(source, scope, *, clock=None, retention_days=30, prune_every=32)`. `retention_days` is 1 to 365.

On the Databricks host, list `notify` in the stores binding's `components`, run `stores-migrate`, and put the channel settings in the `notify` setting of the
stores binding. The host builds the ledger, reads credentials from the `secrets` binding, sends through the `egress` transport and addresses
people from the roster. A credential is read only for a send the channel's permission allows.

One that cannot be read fails that send as `unavailable`, not the host's start.

## Minimal example

```python
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.notify import COMPONENT, PostgresSendLedger

source = ConnectionSource(SourceSettings(conninfo=dsn, schema="batten_store"))
await source.prepare([COMPONENT])
ledger = PostgresSendLedger(source, "my-app")
```

Pass the ledger as the third argument of `NotifyBindingConfig`, as in [batten.notify.smtp](provider-notify-smtp.md).

## Local testing

Run against native PostgreSQL 18 (`tests/stores`, `tests/notify`). `tests/lakebase/lakebase_fake.py` is the local stand-in for Lakebase's roles
and durability profile.

## Known limits

- `claim` reserves the key and takes the channel, recipient and daily tokens in one transaction in database time. Windows are fixed buckets,
  so a ceiling may admit up to twice its count across a bucket boundary.
- Accepted keys keep their receipt for `retention_days`. A second instance reclaims an expired lease only for the same recipient and template.
- No address, subject or body is stored.
- Delivery is at-least-once: a crash after the provider accepted can send again once the claim lease ends.
- Whether an app can reach a mail or chat host through the workspace egress policy is unmeasured.
