---
ddx:
  id: CONTRACT-030
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-014
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
---

# CONTRACT-030: Declarative effects

**Contract ID**: CONTRACT-030
**Type**: application vocabulary and host behavior; no code
**Version**: proposed 0.1.0
**Related**: CONTRACT-003/014/027; the capability contracts it targets (007, 018, 020–026)

## Status

Proposed. Nothing here is built. UMF 0.10.13 added a workflow language with typed external
effects (action identity, revision pin, durable intent, declared outcomes), which this repository
does not yet pin (0.10.8). This contract must be reconciled with it before anything is built: see
[ADR-020](../adr/ADR-020-workflows-use-umf-workflow-declarations.md). The effect kinds
below are Batten's binding of such effects to capabilities, not a separate effect language. This is one slice of the declarative bar in
[SD-003](../solution-designs/SD-003-declarative-coverage.md), not the whole of it: chat, graph
projection and workflows need constructs this version does not define, and version 1 should be
revised against them before it is built. Today a capability can be declared in `requires` and approved
in the permission ledger, but the only way an operation can use it is a procedural hook, a Python
function that holds the capability context. That makes the escape hatch the default mechanism,
and it keeps every capability out of hosts that admit no hook code (the Databricks standalone host admits
hooks only as operation names the operator backs with code, and only with a durable ledger). This contract lets an operation declare what it does with a capability,
and lets the host do it.

## Purpose

Let an application say, in its declaration and with no code, "when this operation succeeds, send
this notification, publish this message, start this job, index this record", and have the host
run it through the same capability checks, permission requests and audit as any other use.

Procedural hooks stay for what a declaration cannot express. They are not removed and need no
change.

## Scope and Boundaries

- A declaration **requests**; it never grants. Every effect is a permission request the operator
  approves (CONTRACT-027), on top of the capability resource it targets.
- Effects run **after** the operation has committed, never before, and cannot change its result.
- Values come from a closed, non-Turing-complete expression set, never from code.
- Effects are a Batten extension vocabulary, `batten.effects` 0.1.0, registered like the
  vocabularies in CONTRACT-014. It does not change `batten.application`. Whether this belongs
  upstream in UMF's action vocabulary is open (below).

Not in version 1: effects that call a model, write the graph, invoke an ontology action, send
network requests, use a secret, render a page or fan out over a list. Each needs a result or
looping model this version does not define. Those uses remain hooks.

## Declaration

An application's `batten.effects` payload is a list; each entry attaches to one admitted operation:

```json
{
  "id": "notify-reviewer",
  "operation": "submit-review",
  "when": "committed",
  "do": {
    "notify.send": {
      "channel": "ops-mail",
      "template": "review-submitted",
      "to": "$result.reviewer",
      "values": {"title": "$input.title", "by": "$actor.subject"}
    }
  }
}
```

| Field | Rule |
| --- | --- |
| `id` | Unique within the application; `[a-z][a-z0-9-]{0,62}`. |
| `operation` | An operation ID the application admits, and one that is a mutation. |
| `when` | `committed` only in version 1: the operation reached a committed success. |
| `do` | Exactly one effect kind and its arguments (below). |

At most 8 effects per operation and 64 per application. Effects on one operation run in
declaration order.

### Effect kinds (version 1)

| Kind | Targets | Arguments | Idempotent by |
| --- | --- | --- | --- |
| `notify.send` | A declared notification channel (CONTRACT-022) | `channel`, `template`, `to`, `values` | the notification `key` |
| `realtime.publish` | A declared realtime channel (CONTRACT-023) | `channel`, `value`, `to` for user channels | not idempotent: at most once |
| `messaging.publish` | A declared queue or topic (CONTRACT-007) | `resource`, `payload`, `key` | the message idempotency key |
| `jobs.start` | A declared job (CONTRACT-020/021) | `job`, `inputs` | the run key |
| `vector.upsert` | A declared collection (CONTRACT-026) | `collection`, `id`, `vector`, `readers` | the item `id` |
| `vector.delete` | A declared collection | `collection`, `id` | the item `id` |

Each target must be declared in the same application's capability settings. Naming an undeclared
resource is refused at admission.

### Values

An argument is a literal or a reference:

- `$input.<path>`: a field of the operation's validated inputs.
- `$result.<path>`: a field of the operation's committed result.
- `$actor.subject`: the calling identity.
- `$key`: the operation's idempotency key.

A path is dot-separated names and array indexes, at most 8 deep. There are no functions,
operators, conditions, templates or string building: a notification's text comes from a declared
template, and a computed value must be a field the operation already produced. A reference that
resolves to nothing, or to a value the target refuses (wrong type, over a limit), makes that
effect fail with `effect_failed`; it does not guess a default.

## Behavior

1. **When.** After the operation (and any procedural hook around it) returns a committed success.
   Not for `denied`, `invalid`, `precondition_failed`, `unavailable` or `uncertain`, not for the
   `observe` phase, and not again for an idempotent replay that returns an earlier result unless
   an earlier effect is still pending (rule 3).
2. **As whom.** The calling actor and scope, so recipients, readers and audit are that person's.
   A `jobs.start` runs as the job's approved run-as function, as it does now.
3. **Exactly-once intent, at-least-once dispatch.** The host records the intended effects with the
   operation's outcome, keyed by `<operation key>:<effect id>`, before dispatching. Each effect
   passes that key to its capability, so a repeat is a no-op where the target is idempotent. When
   the same operation key arrives again, any effect not yet recorded as done is dispatched then.
   A mutation operation with effects must carry an operation key; without one the call is
   `invalid_request`. `realtime.publish` has no idempotency, so it is at most once: a crash between
   record and dispatch loses it, and the result says so.
4. **Failure does not change the outcome.** The operation's status is what it was. The result gains
   `effects`: a list of `{id, status, code}` with `status` one of `done`, `pending`, `failed`,
   `refused`. `refused` is a permission or capability refusal; `failed` is a bad value or a
   backend error; `pending` was recorded and not yet dispatched.
5. **Order and isolation.** Effects run one at a time in declaration order. A failure does not
   stop later effects. An effect cannot read another effect's result or change the operation.
6. **Bounds.** Each effect honors its capability's limits (payload size, rate, budget), and
   dispatch is bounded by the host's per-call timeout. Nothing loops.

## Permissions

Each effect derives a permission request `effects/<operation>/<effect-id>` (CONTRACT-027), so an
operator sees "this operation will send mail on every success", with the parameters (kind,
target resource, the references used). Risk class follows the target:

| Kind | Risk class |
| --- | --- |
| `notify.send` | external |
| `jobs.start` | standing |
| `messaging.publish`, `realtime.publish`, `vector.upsert`, `vector.delete` | routine |

The effect permission is required in addition to the target resource's own request (for example
`notify/channel/ops-mail`). Both are checked on every dispatch, so revoking either stops the next
effect, which then reports `refused`. The operation itself is not affected. Local default-allow
and every other ledger mode work unchanged, since an effect is an ordinary request.

## Admission

Admission, with no code executed, refuses with `effect_invalid`:

- an effect on an operation the application does not admit, or on a read;
- an unknown kind, an unknown or undeclared target, or a duplicate `id`;
- a reference outside the four forms, a path over 8 deep, or arguments the kind does not take;
- a target whose declared mode cannot accept the effect (for example `to` on an application
  realtime channel, or `readers` missing where the collection requires them).

A host that has no capability for a target refuses with `capability_unavailable`, as it does for
the declaration itself.

## Audit

Each dispatch is audited as `effect:<operation>:<effect-id>` with the outcome only, beside the
capability's own frame (`notify:send:<channel>` and so on). Never a recipient, value, payload or
reference.

## Error Semantics

| Condition | Error | Effect on the operation |
| --- | --- | --- |
| Declaration invalid or target undeclared | `effect_invalid` at admission | Application not admitted |
| Mutation with effects called without a key | `invalid_request` | Not run |
| Value missing or refused by the target | `effect_failed` in `result.effects` | None |
| Permission or capability refused at dispatch | `effect_refused` in `result.effects` | None |
| Recorded, not yet dispatched | `pending` in `result.effects` | None |

## Conformance

Effects are generated from the declaration, so each kind has a decisive suite (PRD FR-47), run
against any host:

- fires once on a committed success and not on `denied`, `invalid`, `precondition_failed`,
  `unavailable`, `uncertain` or `observe`;
- a replay with the same operation key sends nothing twice where the target is idempotent;
- a crash between commit and dispatch is completed by the next call with the same key;
- a revoked effect permission, or a revoked target permission, yields `refused` and leaves the
  operation result unchanged;
- a missing or ill-typed reference yields `effect_failed` and the other effects still run;
- an effect cannot read or change anything but what its references name;
- audit carries no recipient, value or payload.

## Host Obligations

A host that admits `batten.effects` builds the capabilities the targets need, with the permission
ledger as the gate, and holds a durable record of intended effects (rule 3). Where that record
lives is a host choice; it must be durable across restart. The Databricks standalone host is the
first intended consumer: it admits effects with no hook code (see SD-002).

## Open Questions

1. Whether effects belong upstream in UMF's action vocabulary. UMF owns versioned vocabularies
   for actions and rules; a Batten-only extension may duplicate it.
2. Where the intended-effects record lives so that it is atomic with the commit: in the
   application's own database through the provider (needs a schema and role of its own, see
   SD-002), or in a separate host store with a window between commit and record.
3. Whether a background redrive is needed in version 2, or replay by operation key is enough.
4. The result and looping model for `model.complete`, `graph.apply` and fan-out, which would let
   those uses stop being hooks.
5. Whether `when` should grow `failed`, for example to notify on a refused operation.
