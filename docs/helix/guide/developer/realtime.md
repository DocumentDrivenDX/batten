# Realtime channels

`batten.realtime` implements `batten.realtime.channels/1`
([CONTRACT-023](../../02-design/contracts/CONTRACT-023-realtime.md)): short-lived pushes to
open screens. A message goes to the viewers connected now, at most once, and is never stored.
Correctness must not depend on it; durable delivery is messaging.

## Declare and publish

```python
settings = {"realtime": {"channels": [
    {"id": "invoices", "payload": "invoice-event"},
    {"id": "inbox", "payload": "notice", "scope": "user"},
]}}

from batten.realtime import channel

await channel(context, "invoices").publish({"id": "inv-1", "status": "paid"})
await channel(context, "inbox").publish({"text": "Approved"}, to="sam")   # user scope
```

`publish` returns how many connected subscribers received it. An `application` channel
refuses `to`; a `user` channel requires it. Payloads must be JSON of at most 16 KiB unless the
host binds a validator for the declared payload type (`invalid_value`). Each channel accepts
at most `Limits.publishes` per window (`backpressure`). Every publish is audited as
`realtime:publish:<channel>`, never with the payload.

## Subscribe (viewer)

`GET /api/realtime/<channel>` is a server-sent-events stream for the viewer's own session,
added by `batten.realtime.sse.events_route`. A viewer without a session gets 403, an
undeclared channel 404, and an identity the host's `Access` refuses 403. Each message is an
`event: message` frame whose data is `{channel, value, at}`; comments keep the stream open.
A slow viewer's queue holds `Limits.queue` messages and drops the oldest.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, RealtimeBindingConfig
from batten.realtime import Broker

broker = Broker(access, validators={"invoice-event": is_invoice_event})
HostCapabilities(gate, capture, settings, realtime=RealtimeBindingConfig(broker))
```

`access.allowed(subject, channel)` decides who may subscribe. The local host builds a broker
by itself when `realtime` is declared (any person who can log in may subscribe) and mounts the
route; `LocalApplication.realtime` replaces it.

## Limits

- The broker is in memory, so only viewers connected to the publishing process receive a
  message. There is no Databricks or multi-host provider.
- The browser client does not subscribe yet.
- Payload types are not checked against UMF types.
