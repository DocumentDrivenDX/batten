---
ddx:
  id: CONTRACT-032
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: FEAT-002
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: ADR-022
      kind: derived_from
    - id: CONTRACT-033
      kind: informed_by
---

# CONTRACT-032: Operations as model tools

**Contract ID**: CONTRACT-032
**Type**: binding rule, served by `batten.tether`
**Version**: 0.1.0
**Related**: [CONTRACT-001](CONTRACT-001-public-host-api.md) (operations), ADR-022 (Tether binding),
CONTRACT-033 (agent sessions and the agent declaration)
**Status**: Proposed. Design only; nothing is built.

## Purpose

PRD FR-9 says every surface reaches the same declared operation through the same gate. An agent's
tools are one more surface.

This contract says how a declared operation becomes a Tether tool, and how a tool call becomes one
`Host.invoke`. The call is validated, permission-checked, audited and idempotent exactly like a
call from the browser.

## Scope and Boundaries

- **In scope:**
  - the tool definition for one operation;
  - the call path;
  - the idempotency key;
  - the mapping of outcomes to tool results.
- **Out of scope:**
  - which operations an agent may use (CONTRACT-033 declares them);
  - MCP tools (a later record);
  - operations with selection kinds (`Operation.selection_kinds`), which take a selection rather
    than inputs and are not offered as tools in version 0.1.
- **Only metadata batten already has.** A batten `Operation` exposes `id`, `mutation` and
  `selection_kinds` (`packages/batten/src/batten/contracts/__init__.py:30-34`). It carries no
  description and no input schema. The description and the JSON Schema a model needs come from the
  agent declaration's tool entry (CONTRACT-033), written by the application author next to the
  operation. Batten does not invent them.

## Normative Surface

### Tool definition

For each tool entry in an agent declaration:

| Tether tool field | Source |
| --- | --- |
| `name` | The entry's `name`, default the operation id. `[a-z][a-z0-9_]{0,62}`, unique in the agent |
| `description` | The entry's `description`. Required; at most 1 KiB |
| `input_schema` | The entry's JSON Schema object. Required. It must not name inputs the host fills (actor, scope) |
| effect | `read_only` when `Operation.mutation` is false, otherwise `effectful` |
| approval | `always_ask` when the entry says so. An effectful tool without it follows the agent's approval mode |

Admission refuses a declaration whose operation is unknown, has selection kinds, or whose entry
lacks a description or schema.

### Call path

1. Tether validates the arguments against `input_schema`, then runs the approval and policy steps
   (CONTRACT-033).
2. `batten.tether` calls:

   ```text
   host.invoke(OperationCall(
       operation=<operation id>,
       inputs=<validated arguments>,
       key=<derived key>,
       confirmation=<approval reference, when Tether recorded one>,
   ))
   ```

   The call runs as the turn's actor, in the request scope the turn holds. The host validates
   inputs again against the operation's own declaration. The tool schema narrows; it never widens.
3. Each invoke has the operation's own deadline. The turn deadline (CONTRACT-033) bounds the whole
   turn.

### Idempotency key

`Host.invoke` accepts only `[a-f0-9-]{32,36}` as a key and refuses anything else as `invalid_key`
(`packages/batten/src/batten/runtime/__init__.py:352`). The key is therefore a UUID, derived and
stable:

```text
key = uuid5(BATTEN_TOOL_NAMESPACE, "<application>\n<session id>\n<invocation id>").hex
```

`BATTEN_TOOL_NAMESPACE` is a fixed UUID published with the binding. Tether's invocation id is
stable across resume, so a resumed call reuses the key. The host then returns the recorded outcome
for the same inputs, and refuses the same key with other inputs (CONTRACT-001 command identity).

### Results

| `OperationOutcome` | Tool result the model sees |
| --- | --- |
| `succeeded` | The result value as JSON, capped by Tether's `max_result_bytes` |
| `denied`, `invalid`, `not_found`, `precondition_failed` | `is_error`, text `denied: <code>` or `<status>: <code>`, with no host detail |
| `unknown` (outcome uncertain) | `is_error`, text `uncertain`. Tether records an unresolved effect for an effectful tool and does not retry it |
| timeout | `is_error`, text `unavailable` |

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Operation unknown or has selection kinds | admission | `invalid_declaration` |
| Missing description or schema | admission | `invalid_declaration` |
| Arguments fail the tool schema | Tether, no invoke | `invalid_arguments` |
| Host refuses | tool result | the host's code |
| Same key, other inputs | tool result | `key_conflict` |

## Conformance

Tests run on the approval desk with Tether's scripted model.
1. `list` and `get` become `read_only` tools, and `decide` an `effectful` one. The definitions
   equal the declaration's entries.
2. Invalid arguments produce a typed error and no invoke, checked by the absence of an audit frame.
3. A call the host denies returns `denied: <code>` to the model and writes one refusal frame.
4. Resuming an approved `decide` after a restart sends the same key. The row changes once.
5. Every derived key matches `[a-f0-9-]{32,36}`, and the same inputs derive the same key.

## Who needs it

Any batten application whose assistant should act only through the application's declared
operations. The first is the approval desk: `list`, `get`, and `decide` behind approval.

## Open Questions

1. Should operations with selection kinds become tools, and how would a model name a selection?