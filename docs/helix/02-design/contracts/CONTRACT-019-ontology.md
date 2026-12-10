---
ddx:
  id: CONTRACT-019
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
    - id: batten.ontology.settings
      version: "0.1.0"
      title: Ontology requirement settings
      path: docs/helix/02-design/schemas/ontology.schema.json
      schemaFormat: json-schema
---

# CONTRACT-019: Ontology

**Contract ID**: CONTRACT-019
**Type**: host capability; portable module and Arras adapter ship
**Version**: 0.1.0; capability `batten.ontology/1`
**Related**: ROADMAP; the Arras README; CONTRACT-003/004

## Purpose

Read and act on a shared ontology of types, relationships and actions, where every read names the backend that served it, its position and its consistency.

## Scope and Boundaries

Version 1 is reads, declared actions and the audit trail of actions, as the calling person. Authoring the ontology, replicas and a feed between backends are outside version 1. The first provider is Arras, which reads through Truss or an in-memory adapter. Arras has no adapter over Batten tables, so an application that needs both relational data and the ontology holds both until a shared backend exists.

The in-process provider ships; the HTTP provider ships and is tested against a fake Arras host. Nothing has run on a workspace.

## Normative Surface

`ontology.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.ontology, version: '1'}`. `modules` names the ontology modules the application reads; `actions` the declared actions it may invoke; `consistency` is `latest` or `bulk`. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.ontology.ontology(context)` returns an `Ontology` with `read(statement, params)` returning rows plus `served_by`, `position` and `consistency`, and `invoke(action, inputs)` returning a receipt. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. Calls run as the calling person with that person's credential; Batten keeps no service identity and no cache.
2. A read result always carries `served_by`, `position` and `consistency`.
3. Only declared modules and actions are reachable; an action runs its preconditions before any effect.
4. Providers: `batten.ontology.arras` (in-process Arras session, host `local`) and `batten.ontology.arras_http` (an Arras host's operator surface over the egress transport, for the Databricks host). The HTTP provider takes the person's credential from the host's identity binding, refuses a call with none (`permission_denied`, nothing sent), never falls back to a service identity, sends an optional gateway bearer in `Authorization` and the person's token in a second operator-named header, maps each declared action slug to an Arras `module/action` from the operator binding, caps `limit` at 100 (`truncated` says so), requires an idempotency key to invoke by default, and never retries an invocation.
5. The MCP surface of Arras is a separate module (`mcp`) and does not widen what this capability allows.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Module or action not declared | `unknown_ontology_item` | No |
| Person lacks access | `permission_denied` | No |
| Precondition failed | `precondition_failed` | After re-read |
| Backend unavailable | `unavailable` | Yes |

## Open Questions

1. Whether Batten's platform model (CONTRACT-009) is an ontology module.
2. Decided: the Databricks host wraps the HTTP operator surface; the local host embeds. Open: who builds and runs the Arras host that Databricks calls.
