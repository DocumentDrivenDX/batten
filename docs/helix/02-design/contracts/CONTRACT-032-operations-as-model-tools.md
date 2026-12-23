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
**Status**: Accepted; built in `batten.tether` (SD-010 slice 2). Decisions taken while building
are recorded under [Decisions](#decisions).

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
  - MCP tools ([CONTRACT-039](CONTRACT-039-mcp-server.md));
  - selections: a tool always calls the operation's plain form with inputs and never sends a
    `Selection`, even when the operation also declares `Operation.selection_kinds`.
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
| `name` | The entry's `name`, default the operation id. `[a-z][a-z0-9_]{0,62}`, unique in the agent; one name means one entry across the application's agents |
| `description` | The entry's `description`. Required; at most 1 KiB |
| `input_schema` | The entry's JSON Schema object. Required. It must not name inputs the host fills (actor, scope) |
| effect | `read_only` when `Operation.mutation` is false, otherwise `effectful` |
| approval | `always_ask` when the entry says so. An effectful tool without it follows the agent's approval mode |

Admission refuses a declaration whose operation is unknown or person-only (CONTRACT-037), or
whose entry lacks a description or schema. The schema uses the subset `batten.model` checks structured output
with (`type`, `properties`, `required`, `items`, `enum`, `additionalProperties`), its `type` is
`object`, and it names no `actor` or `scope` property. Two agents of one application that use the
same tool name must declare the same entry, because Tether keeps one tool registry per client.

### Call path

1. Tether validates the arguments against `input_schema`, then runs the approval and policy steps
   (CONTRACT-033).
2. `batten.tether` calls:

   ```text
   host.invoke(OperationCall(
       operation=<operation id>,
       inputs=<validated arguments>,
       key=<derived key>,
   ))
   ```

   The call is `Host.invoke_scoped`, so a host with hooks opens a scope for the turn's actor. The
   actor is the host actor the gate resolved, carried on the Tether actor's credential; a tool
   context without one is answered `denied: unauthenticated` and nothing is invoked. The host validates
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

Only an effectful tool sends the key. A read-only tool sends none and the host assigns its own
invocation id: a read needs no command identity, and the approval desk's native reads refuse a
key.

`BATTEN_TOOL_NAMESPACE` is `6f1f6c0e-3b1d-5c43-9a55-0b8a7d2f4e10`, published as
`batten.tether.BATTEN_TOOL_NAMESPACE`. The batten provider supplies the session id to the tool
through Tether's provider capabilities. Tether's invocation id is stable across resume, so a
resumed call reuses the key; tools are declared `replay: safe` for that reason. The host then returns the recorded outcome
for the same inputs, and refuses the same key with other inputs (CONTRACT-001 command identity).

### Results

| `OperationOutcome` | Tool result the model sees |
| --- | --- |
| `succeeded` | The result value as compact JSON, capped by Tether's `max_result_bytes` |
| `denied`, `invalid`, `not_found`, `precondition_failed` | Text `<status>: <code>` (for example `denied: DENIED`), with no host detail |
| `uncertain` on an effectful tool | The tool raises; Tether records the call `interrupted` with `outcome_unknown`, an unresolved effect it does not retry |
| `uncertain` on a read-only tool | Text `uncertain` |
| `unavailable`, including a timeout | Text `unavailable` |

Tether 0.3.2 gives a tool no way to mark its own result an error without discarding its text, so
a host refusal is an ordinary tool message whose text starts with the status. Argument errors are
Tether's own `is_error` result, `invalid_arguments`.

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Operation unknown | admission | `invalid_declaration` |
| Operation person-only (CONTRACT-037) | admission | `invalid_declaration`, detail `person_only` |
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

Slice 2 runs 1, 2, 3 and 5 as unit tests (`tests/agent`, with Tether's scripted model and
in-memory store) and 1, 3, 4 and 5 natively on the approval desk
(`tests/agent/test_desk_tools_native.py`), where 4 reruns one invocation and checks that the row
changed once. The rerun after a process restart is CONTRACT-033 conformance 7.

## Who needs it

Any batten application whose assistant should act only through the application's declared
operations. The first is the approval desk: `list`, `get`, and `decide` behind approval.

## Decisions

Taken while building slice 2; each is the smallest option that meets the conformance cases.

1. **Selection kinds (former open question 1).** A tool never sends a selection; it calls the
   operation's plain form. The approval desk's `list` and `get` declare selection kinds for
   GraphQL and also answer plain calls, so they are tools. An operation that answers only
   selections refuses the plain call, and the model sees that typed refusal. Naming a selection
   from a model would need a form the host can check; no application needs it yet.
2. **No confirmation reference.** Tether's tool context carries no approval reference, so
   `OperationCall.confirmation` is not set. Tether's own approval gate (CONTRACT-033) runs before
   the tool, and the host's own confirmation rules still apply to the operation.
3. **Refusals as text.** See [Results](#results).
4. **One registry.** A tool name is one entry across the application's agents.
5. **Keys for changes only.** See [Idempotency key](#idempotency-key).

## Open Questions

None.