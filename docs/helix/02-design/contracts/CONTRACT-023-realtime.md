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
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.realtime.channels/1`
**Related**: the studio's in-process socket server; CONTRACT-003/004

## Purpose

Push short-lived updates to open screens, so a screen reflects changes others make without polling.

## Scope and Boundaries

Version 1 is ephemeral broadcast to subscribers of a named channel, scoped by the viewer's access. Durable delivery, history and replay belong to `batten.messaging.channels/1`, which this does not replace. Binary streams and peer-to-peer are outside version 1.

This is a first design. Names of client functions are proposed and nothing here is built.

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
2. A subscriber receives only messages its identity is allowed to see.
3. Payloads are typed; a value that fails its type is refused.
4. Messages are not stored.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Channel not declared | `unknown_channel` | No |
| Payload invalid | `invalid_value` | No |
| Rate limit | `backpressure` | Yes |

## Open Questions

1. How this relates to the studio's TypeScript socket server.
2. Whether the browser client contract (`browser-client`) must land first.
