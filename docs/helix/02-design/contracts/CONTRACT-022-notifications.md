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
**Type**: host capability, built in `batten.notify`
**Version**: 0.1.0; capability `batten.notify/1`
**Related**: the studio's Next list; CONTRACT-003/004

## Purpose

Send a message to a person through a channel the host provides, such as email or a chat service.

## Scope and Boundaries

Version 1 is one-way messages to a named person or group through declared channels. Conversations, inbound messages and delivery tracking beyond accepted or refused are outside version 1. A channel that calls an external service uses `batten.network.egress/1` and `batten.secrets/1` in its provider; the application never holds the credential.

Built in `batten.notify`; see [the guide](../../guide/developer/notifications.md). Differences from the first design: `send` takes a required keyword `key`; the host binds each channel to a backend and operator-owned templates, and supplies a directory that maps an identity to an address; templates are `$name` text filled from typed values.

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
3. `send` is idempotent by a caller key through a `SendLedger`. `claim` reserves the key and takes the rate tokens in one step before delivery; `commit` records the receipt; `release` frees the key after a failed delivery. A repeat key returns the first receipt and sends nothing; a live claim is `backpressure` (`in_flight`); reusing a key with another recipient or template is `invalid_request`. A replay renders the template and looks up the directory before `claim`. Delivery is at most one concurrent attempt per key and at-least-once overall: a crash after the provider accepted and before `commit`, a lease that ends first, or an ambiguous provider failure can send again. A failure that may have been delivered, such as a timeout, releases the key, so a retry can duplicate at once, not only after the lease; the lease should cover the credential fetch and the commit as well as the delivery. A backend with a `format` escapes values for the service that renders them. The in-memory ledger forgets keys on restart. The PostgreSQL ledger (`batten.postgres.notify`) keeps an accepted key and its receipt for 30 days, after which the same key sends again; a claim is held by a lease measured in database time, and a second instance reclaims it only after the lease ends and only for the same recipient and template. Its windows are fixed buckets aligned to database time, so a ceiling may admit up to twice its count across a bucket boundary; the in-memory windows slide. Neither ledger stores an address, a subject or a body. A deployed Databricks host admits notification channels only over the PostgreSQL ledger, built from the stores binding.
4. The operator bounds each channel: sends per window, a daily cap, a per-recipient window, and an allowlist of identities (checked before the directory; a refused identity is `recipient_refused`). A full window is `backpressure`. Ceilings are binding settings, not grant parameters.
5. The audit trail records channel, recipient identity and outcome, never the body.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Channel or template not declared | `unknown_channel` | No |
| Recipient refused (not allowed, no address, invalid address, or the provider permanently refused it) | `recipient_refused` | No |
| Rate limit, or a key already in flight | `backpressure` | Yes |
| Key reused with another recipient or template | `invalid_request` | No |
| Provider failure | `unavailable` | Yes |
| Malformed key, value or declaration | `invalid_request` | No |
| Scope no longer live | `permission_denied` | No |
| No binding for a declared channel or template | `capability_unavailable` | No |

## Open Questions

1. Whether notifications are a client of messaging (CONTRACT-007) in the provider. Resolved for now: no; a backend is a small protocol.
2. Which chat services are in the first provider. Resolved: none natively; a chat channel uses the generic HTTPS backend with a directory that returns a chat id. Not run against any service.
