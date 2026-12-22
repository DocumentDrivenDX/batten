---
ddx:
  id: CONTRACT-023
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.realtime.channels.settings
      version: "0.1.0"
      title: Realtime channels requirement settings
      path: docs/helix/02-design/schemas/realtime.schema.json
      schemaFormat: json-schema
---

# CONTRACT-023: Realtime channels

**Contract ID**: CONTRACT-023
**Type**: host capability, built in `batten.realtime`
**Version**: 0.1.0; capability `batten.realtime.channels/1`
**Related**: the studio's in-process socket server; CONTRACT-003/004

## Purpose

Push short-lived updates to open screens, so a screen reflects changes others make without polling.

## Scope and Boundaries

Version 1 is ephemeral broadcast to subscribers of a named channel, scoped by the viewer's access. Durable delivery, history and replay belong to `batten.messaging.channels/1`, which this does not replace. Binary streams and peer-to-peer are outside version 1.

Built in `batten.realtime`; see [the guide](../../guide/developer/realtime.md). The broker serves one process unless the host binds a `Relay` (the protocol is built, no relay ships yet). Differences from the first design: the host settings key is `realtime` (its value holds `channels`); `publish(value, *, to=None)` returns the number of connected subscribers reached on the publishing process (with a relay, viewers on other instances are not counted, so 0 does not mean nobody is watching), and a `user` channel requires `to` while an `application` channel refuses it; subscription is a server-sent-events route (`batten.realtime.sse.events_route`) under the viewer's session; the host supplies an `Access` check (the operator's audience list, `AudienceAccess`; an application channel with no audience refuses the host) and optional payload validators; subscribing is also checked against the ledger key `realtime/channel/<id>` and checked again on every keepalive, and a person or process over its subscription cap gets 429 (`backpressure`).

## Normative Surface

`realtime.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.realtime.channels, version: '1'}`. `channels` is a list of `{id, payload, scope}`. `payload` names a declared UMF type; `scope` limits who receives a message. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.realtime.channels.channel(context, id)` returns a `Channel` with `publish(value)`. Subscription is by the browser client under the viewer's own session. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. A message is delivered at most once per connected subscriber and may be lost; correctness must not depend on it.
2. A subscriber receives only messages its identity is allowed to see. The route asks who the viewer is and whether they may see the channel when it opens and at every keepalive, 15 seconds by default, also with a broker the application supplies. If it cannot find out who the viewer is, they are not admitted. A viewer the host no longer admits receives nothing after the next check. A host may also give the route its own question, whether it still admits the person (`events_route(..., admitted=...)`); the route then asks it at the open and at each check, before the channel's access. The Databricks host gives `still_admitted`, which reads a person's workspace groups again with the token the stream holds (CONTRACT-001, admission by group).
3. Payloads are typed; a value that fails its type is refused.
4. Messages are not kept as history. A broker with a shared relay may hold a message for at most 30 seconds (the PostgreSQL relay, in the store schema) so the other instances can deliver it; a subscriber that connects later never receives it, and an instance that does not poll within that time never sees it. `publish` returns the viewers reached on the publishing instance, so 0 does not mean nobody is watching.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Channel not declared | `unknown_channel` | No |
| Payload invalid | `invalid_value` | No |
| Rate limit | `backpressure` | Yes |
| Missing or unwanted `to`, malformed declaration | `invalid_request` | No |
| Viewer not allowed, or scope not live | `permission_denied` | No |
| No binding for declared channels | `capability_unavailable` | No |

## Open Questions

1. How this relates to the studio's TypeScript socket server. Open: the browser client is not built.
2. Whether the browser client contract (`browser-client`) must land first.
