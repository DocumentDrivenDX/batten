---
ddx:
  id: CONTRACT-022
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
    - id: batten.notify.settings
      version: "0.1.0"
      title: Notifications requirement settings
      path: docs/helix/02-design/schemas/notifications.schema.json
      schemaFormat: json-schema
---

# CONTRACT-022: Notifications

**Contract ID**: CONTRACT-022
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.notify/1`
**Related**: the studio's Next list; CONTRACT-003/004

## Purpose

Send a message to a person through a channel the host provides, such as email or a chat service.

## Scope and Boundaries

Version 1 is one-way messages to a named person or group through declared channels. Conversations, inbound messages and delivery tracking beyond accepted or refused are outside version 1. A channel that calls an external service uses `batten.network.egress/1` and `batten.secrets/1` in its provider; the application never holds the credential.

This is a first design. Names of client functions are proposed and nothing here is built.

## Normative Surface

`notifications.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.notify, version: '1'}`. `channels` is a list of `{id, kind, templates?}`; `kind` is `email` or `chat`. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.notify.channel(context, id)` returns a `Channel` with `send(recipient, template, values)` returning a receipt. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. Recipients are identities known to the host, not free-form addresses, unless the binding allows it.
2. Messages are built from declared templates and typed values; the application supplies no raw header.
3. `send` is idempotent by a caller key and bounded by a rate limit.
4. The audit trail records channel, recipient identity and outcome, never the body.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Channel or template not declared | `unknown_channel` | No |
| Recipient refused | `recipient_refused` | No |
| Rate limit | `backpressure` | Yes |
| Provider failure | `unavailable` | Yes |

## Open Questions

1. Whether notifications are a client of messaging (CONTRACT-007) in the provider.
2. Which chat services are in the first provider.
