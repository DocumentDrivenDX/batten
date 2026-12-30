# Realtime channels

Providers: [`batten.realtime.sse`](provider-realtime-sse.md), [`batten.postgres.realtime`](provider-postgres-realtime.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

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

`publish` returns how many connected subscribers on this process received it; with a relay
bound, viewers on other instances are not counted, so 0 does not mean nobody is watching. An `application` channel
refuses `to`; a `user` channel requires it. Payloads must be JSON of at most 16 KiB unless the
host binds a validator for the declared payload type (`invalid_value`). Each channel accepts
at most `Limits.publishes` per window (`backpressure`). Every publish is audited as
`realtime:publish:<channel>`, never with the payload. A publish is recorded as a change: if
its start cannot be recorded nothing is sent (`audit_unavailable`), and if its ending cannot,
the code is `uncertain` because viewers may already have the message.

## Subscribe (viewer)

`GET /api/realtime/<channel>` is a server-sent-events stream for the viewer's own session,
added by `batten.realtime.sse.events_route`. A viewer without a session gets 403, an
undeclared channel 404, an identity the host's `Access` or the permission ledger refuses 403,
and a person or process over its cap (`Limits.subscribers_per_subject`, default 8;
`Limits.subscriptions`, default 1000) 429. Each message is an `event: message` frame whose data
is `{channel, value, at}`; comments keep the stream open. A slow viewer's queue holds
`Limits.queue` messages and drops the oldest.

Subscribing is checked against the ledger key `realtime/channel/<id>`, the key that gates
publishing, and asked again on every keepalive (15 s), as is the host's own sign-in. A viewer whose
grant is revoked, who leaves the audience, or whom the host no longer admits receives nothing more
after one keepalive, and the stream ends within two. On the local host the last case is a person
who was revoked (`LocalIdentities.revoke`), who signed out, or whose session expired. On the
Databricks host it is also a person a workspace group admitted who has left it, or whose token has
gone: `events_route(..., admitted=...)` asks the host's `still_admitted` when the stream opens and
at each keepalive, before the audience and the ledger. Each subscribe is
audited as `realtime:subscribe:<channel>` (`ok`, a refusal code, or `revoked`).

A page that stays open longer than its session must sign in again. When the session's lifetime ends,
the stream ends, the browser's `EventSource` connects again by itself, and that request gets 403. An
`EventSource` does not try again after a 403: its `error` event comes with `readyState` `CLOSED`. Sign
the person in again there, then open a new `EventSource`.

## Bind (host)

```python
from batten.capabilities import HostCapabilities, RealtimeBindingConfig
from batten.realtime import Broker

broker = Broker(access, validators={"invoice-event": is_invoice_event})
HostCapabilities(gate, capture, settings, realtime=RealtimeBindingConfig(broker))
```

`access.allowed(subject, channel)` decides who may subscribe. `AudienceAccess(audiences,
is_person)` is the operator's list: `audiences` maps each channel id to `"everyone"` (every
identity the host admits) or a set of subjects. A `user` channel needs no entry; an
`application` channel with no entry, or an entry for an undeclared channel, refuses the host at
admission (`capability_unavailable`).

The local host builds a broker with `AudienceAccess` by itself when `realtime` is declared and
mounts the route. Audiences come from `LocalApplication.realtime_audiences`, else from
`realtime-audiences.json` in the data directory, else `everyone` for each application channel;
`LocalRuntime.initialize` writes that file so the choice is visible and can be narrowed.
`LocalApplication.realtime` replaces the broker. `LocalRuntime.serve` ends open streams before
uvicorn waits for connections, and cuts any response still open 5 seconds later.

The deployed Databricks host admits `realtime` when the operator passes
`DatabricksBindings(realtime=RealtimeBindingConfig(broker))` and mounts the same route as the
forwarded person. For an app on more than one instance (up to five), put `realtime` in the stores binding's `components` and give it `"realtime": {"audiences": {"<channel>": "everyone" | ["<subject>", ...]}}`; leave `DatabricksBindings.realtime` unset and the host builds the broker with the PostgreSQL relay (`batten.postgres.realtime`) in the store schema. Stop it with `DrainingServer(config, broker.aclose)`: uvicorn waits for open
connections before it stops the app, and a stream never ends by itself. Call `Broker.aclose()`
yourself otherwise.

A `Broker` may take a `relay` (the `Relay` protocol) that hands messages to the other instances
of an app; `Broker.send` returns `Sent(local, relayed)`. A relay failure is absorbed: viewers
here still get the message and the publish is audited `relay_lost`. The PostgreSQL relay polls a table twice a second on each instance that has a viewer (none otherwise), holds a message in the store schema for up to 30 seconds, and shares the publish ceiling across instances in fixed buckets, so it may admit up to twice the ceiling across a bucket boundary. Order is kept per sender; a message purged before an instance read it is lost without a signal.

## Limits

- Without a relay the broker is in memory, so only viewers connected to the publishing process
  receive a message. A Databricks app on one instance may bind an operator broker
  (`compute_max_instances = 1`; the app cannot read the instance count); on several it needs
  the stores binding's relay. `publish` counts the viewers on the publishing instance only.
- The PostgreSQL relay's store tests ran on a Databricks Lakebase (2026-12-09), but a declared channel has not run on a workspace. The Apps proxy ended an agent's
  event stream after 301 seconds (2026-12-15), so expect a channel's stream to end then too.
- The browser client does not subscribe yet.
- Payload types are not checked against UMF types.
