<!-- provider: batten.postgres.realtime -->
<!-- store: A PostgreSQL table that each instance polls -->
<!-- evidence: Relay store tests ran on Lakebase (2026-12-09); the relay also ran in an App; a declared channel has not run on a workspace -->
<!-- helix:publish audience=developer page=provider-postgres-realtime kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-3/0f5fc3ea926680f5 -->
<!-- helix:source packages/batten-local/src/batten/postgres/realtime.py sha256:8121a2290487ff6f -->
<!-- helix:source docs/helix/guide/developer/realtime.md sha256:35ca77a296ca564d -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-023-realtime.md sha256:2eb450acdc61ba04 -->

# batten.postgres.realtime

`PostgresRealtimeRelay` hands realtime messages from one app instance to the others. It lets a Databricks app on several instances (up to five) reach every connected viewer.

## Configuration

`PostgresRealtimeRelay(source, scope, *, poll_interval_s=0.5, retention_s=30.0, clock=None)`.

On the Databricks host, put `realtime` in the stores binding's `components`. Give it `"realtime": {"audiences": {"<channel>": "everyone" | ["<subject>", ...]}}`. Leave `DatabricksBindings.realtime` unset, and the host builds the broker with this relay. Stop the host with `DrainingServer(config, broker.aclose)`, because a stream never ends by itself.

## Minimal example

```python
from batten.postgres import ConnectionSource, SourceSettings
from batten.postgres.realtime import COMPONENT, PostgresRealtimeRelay

source = ConnectionSource(SourceSettings(conninfo=dsn, schema="batten_store"))
await source.prepare([COMPONENT])
relay = PostgresRealtimeRelay(source, "my-app")
```

Pass the relay to the broker's `relay` argument. `Broker.send` then returns `Sent(local, relayed)`.

## Local testing

Run against native PostgreSQL 18 (`tests/stores`, `tests/realtime`). `tests/lakebase/lakebase_fake.py` imitates Lakebase's roles. [batten.realtime.sse](provider-realtime-sse.md) is the stand-in without a relay.

## Known limits

- A message stays in the store schema for up to 30 seconds. A viewer who connects later never receives it, and a message purged before an instance read it is lost without a signal.
- Delivery is at most once. Order is kept per sender.
- Each instance with a viewer polls twice a second. An instance with no viewer does not poll.
- The publish ceiling is shared in fixed buckets, so it may admit up to twice the ceiling across a bucket boundary.
- A relay failure is absorbed: viewers on this instance still get the message and the publish is audited `relay_lost`.
- The Apps proxy closes every connection after about 300 seconds (a stream with an event every 60 seconds ended at 301 seconds). A viewer must reconnect, and nothing is replayed.
