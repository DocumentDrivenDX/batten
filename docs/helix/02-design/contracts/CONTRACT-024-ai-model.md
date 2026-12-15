---
ddx:
  id: CONTRACT-024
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
    - id: ADR-022
      kind: informed_by
  schemas:
    - id: batten.model.settings
      version: "0.1.0"
      title: AI model requirement settings
      path: docs/helix/02-design/schemas/ai-model.schema.json
      schemaFormat: json-schema
---

# CONTRACT-024: AI model

**Contract ID**: CONTRACT-024
**Type**: host capability, built in `batten.model`
**Version**: 0.1.0; capability `batten.model/1`
**Related**: PRD FR-26; the `gateway` module; the studio's `uxbs.model`; CONTRACT-003/004

## Purpose

Call a language model through a host-managed alias with a budget, so applications name a capability and never a vendor, key or endpoint.

## Scope and Boundaries

Version 1 is text and structured-output completion through a named alias. Fine-tuning, embeddings (see `batten.search.vector/1`), agent sessions (the `tether` module) and model hosting are outside version 1. The `gateway` module is the host machinery that serves aliases.

Built in `batten.model`; see [the guide](../../guide/developer/ai-model.md). Differences from the first design: the host settings key is `model` (its value holds `aliases`); `complete(messages, *, schema=None, max_tokens=None)` takes `{role, content}` messages and returns a `Completion` with `text`, `usage` and, for a schema, a validated `value`; a `schema` needs an alias declared `structured` and is checked as a JSON Schema subset; the host binds each alias to a model, a provider and a token `Budget`; the audit outcome carries `in=` and `out=` token counts.

## Normative Surface

`ai-model.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.model, version: '1'}`. `aliases` is a list of `{id, purpose?, max_output_tokens?, structured?}`. The host binds each alias to a model and a budget. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.model.alias(context, id)` returns an `Alias` with `complete(messages, *, schema=None)` returning text or a value valid against `schema`, plus usage. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. The host chooses the model; the application sees alias, usage and result only.
2. Calls are bounded by the alias's output cap and the host's budget; exhaustion is a refusal, not a charge. A call reserves its estimate before it is sent and settles what it used, so concurrent calls cannot pass the budget together. A call that fails before the provider answers is not charged; one cut short after that, or answered without a token count, keeps its estimate. The host chooses where spend is counted (`SpendStore`): in memory, or in the PostgreSQL stores schema, where one budget covers every instance and survives a restart. When that store cannot answer, the call is refused (`unavailable`; `budget_unavailable` for an agent) and nothing is sent.
3. Model-started writes need the approval rules of the operation they invoke; this capability itself writes nothing.
4. Audit records alias, actor, token counts and outcome, not prompt text.

### Amendment: tool and stream calls for agents

**Status**: Accepted with ADR-022 and CONTRACT-033, and built in `batten.tether` (SD-010 slice 1).
Version 1 above is unchanged for `complete`.

1. **Agents only.** Tool calling and streaming are reached only through `batten.tether`. The
   binding serves Tether's `ModelPort` from a declared alias (`batten.tether.AliasModel`, one
   port per host; Tether's `request.model` is the agent's alias). `Alias` gains no public
   `stream` or tool method for application code; there is no non-agent caller yet.
2. **One alias path.** A Tether model call through the binding is checked against
   `model/alias/<alias>` in the ledger (operation name `model:stream:<alias>`), charged to the
   alias's `Budget`, and audited with alias, actor, token counts and outcome, never text. The
   call is refused before any request when the budget is exhausted. The ledger check is
   required: a host without a ledger passes explicit grants (`batten.tether.declared_grants`,
   exactly the declared agents, tools and aliases), never none. An alias the application did not
   declare is `unknown_alias`, and a request never asks for more output than the declared
   alias's `max_output_tokens` (default 1,024), whatever Tether's request says. It is charged on the
   terminal usage. A refusal is Tether's `ModelAttemptDenied` with reason `permission_denied`,
   `budget_exhausted`, `budget_unavailable` or `unknown_alias`, so Tether ends the turn rather than retrying.
3. **Reuse, not a new wire path.** The provider for an agent alias is Tether's own model adapter
   (OpenAI-compatible or Databricks), or a scripted double, wrapped as
   `batten.tether.TetherBackend(port)` and bound as the alias's `backend` in the existing
   `ModelBindingConfig` and `AliasBinding`. `TetherBackend` is also a version-1 `Backend`, so
   `complete` and its structured output (`schema`, an alias declared `structured`) stay as they
   are for the same alias. The agent request carries the binding's model id.
4. **Identity mode per alias.** `AliasBinding.identity` is `application` (the default: the
   host's credential) or `caller`:
   - `caller` sends the signed-in person's credential, which the host supplies on the Tether
     actor (`batten.tether.tether_actor(actor, token=...)`). On Databricks that is the
     forwarded token the gate holds (`ForwardedCredentials.source(actor)`, CONTRACT-017), asked
     for at each call. The turn has a hold of its own with the limits of the request that started
     it, so a call after that hold has ended is refused. The Databricks host refuses to start an
     agent whose alias is not `caller`.
   - A `caller` alias with no live credential is refused (`permission_denied`) and never sent as
     the application. An `application` alias never forwards the person's credential. The host
     sets the mode; the application never does. `complete` has no person's credential to send, so
     it refuses a `caller` alias (`permission_denied`).
   - A model request whose credential is not a host credential for the session's principal is
     refused (`permission_denied`).
5. **Trace.** Each model call has its own span. Its ids go to the provider as `traceparent`
   (`ModelRequest.traceparent`), as CONTRACT-001 states. The span and both frames of the call
   carry the attributes the host gives it (CONTRACT-033 Audit).

Open question 2 below is answered by CONTRACT-032 once accepted: model-started writes reach
operations as tools through `Host.invoke`.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Alias not declared | `unknown_alias` | No |
| Budget exhausted | `budget_exhausted` | After reset |
| Output fails schema | `invalid_output` | Caller decides |
| Provider failure | `unavailable` | Yes |
| Malformed message, schema or declaration | `invalid_request` | No |
| Scope no longer live | `permission_denied` | No |
| No binding for a declared alias | `capability_unavailable` | No |

## Open Questions

1. Whether prompts may be retained for debugging under a binding. Open: version 1 retains nothing.
2. How model-started writes reach operations (see `mcp`).
