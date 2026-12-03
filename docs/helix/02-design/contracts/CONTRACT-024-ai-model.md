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
2. Calls are bounded by the alias's output cap and the host's budget; exhaustion is a refusal, not a charge.
3. Model-started writes need the approval rules of the operation they invoke; this capability itself writes nothing.
4. Audit records alias, actor, token counts and outcome, not prompt text.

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
