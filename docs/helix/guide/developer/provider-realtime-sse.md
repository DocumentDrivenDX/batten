<!-- provider: batten.realtime.sse -->
<!-- store: In memory in one process; no relay -->
<!-- evidence: Local tests; one process only -->
<!-- helix:publish audience=developer page=provider-realtime-sse kind=reference voice=onboarding budget=300 reviewed=2026-12-30/evaluator-providers-3/4e8f6b9ee10fcee2 -->
<!-- helix:source packages/batten/src/batten/realtime/sse.py sha256:01028178d1ee994b -->
<!-- helix:source docs/helix/guide/developer/realtime.md sha256:35ca77a296ca564d -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-023-realtime.md sha256:2eb450acdc61ba04 -->

# batten.realtime.sse

`events_route` serves `batten.realtime.channels/1` to browsers as a server-sent-events stream. A message goes to the viewers connected now, at most once, and is never stored. Durable delivery is messaging.

## Configuration

The operator binds a `Broker(access, validators={...})` with `RealtimeBindingConfig(broker)`. `access.allowed(subject, channel)` decides who may subscribe. `AudienceAccess(audiences, is_person)` maps each channel id to `"everyone"` or a set of subjects.

On the local host the host builds the broker and mounts the route by itself when `realtime` is declared. It takes audiences from `LocalApplication.realtime_audiences`, else from `realtime-audiences.json` in the data directory, else `everyone` for each application channel. `LocalRuntime.initialize` writes that file so the choice is visible. `Limits.subscribers_per_subject` defaults to 8 and `Limits.subscriptions` to 1000.

## Minimal example

```python
from batten.realtime import channel

await channel(context, "invoices").publish({"id": "inv-1", "status": "paid"})
```

A viewer subscribes with `GET /api/realtime/<channel>`. Each message arrives as an `event: message` frame whose data is `{channel, value, at}`. Keepalive comments hold the stream open every 15 seconds.

## Local testing

The in-memory broker is the stand-in for the PostgreSQL relay. Tests are in `tests/realtime`. Open a stream as a fixture person, publish, and check the frame. Revoke the person with `LocalIdentities.revoke` to see the stream end within two keepalives.

## Known limits

- With no relay, `publish` counts viewers on the publishing process only. A count of 0 does not mean nobody is watching.
- Payloads are bounded JSON of at most 16 KiB unless the host binds a validator. They are not checked against UMF types.
- The browser client does not subscribe yet.
- A page that outlives its session must sign in again. `EventSource` does not retry after a 403.
- `LocalRuntime.serve` ends open streams before uvicorn waits, and cuts any response still open 5 seconds later.
