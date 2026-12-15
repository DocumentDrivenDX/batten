---
ddx:
  id: CONTRACT-033
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: FEAT-002
      kind: derived_from
    - id: ADR-022
      kind: derived_from
    - id: ADR-020
      kind: informed_by
    - id: ADR-021
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: SD-010
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
---

# CONTRACT-033: Agent sessions and agent workflows

**Contract ID**: CONTRACT-033
**Type**: host capability, served by `batten.tether` (wheel `novirhyza-batten-tether`)
**Version**: 0.1.0; capability `batten.agent/1`
**Related**: ADR-022 (Tether binding), CONTRACT-032 (operations as tools),
[CONTRACT-024](CONTRACT-024-ai-model.md) (model),
[CONTRACT-027](CONTRACT-027-permission-requests.md) (ledger),
[ADR-021](../adr/ADR-021-capability-state-in-a-schema-of-its-own.md) (store schema)
**Status**: Proposed. Design only; nothing is built.

## Purpose

An application declares an agent workflow:
- its instructions;
- its model alias;
- its tools;
- its step limit;
- the states it moves through, where the current state decides which tools the model is offered and
  which prompt section applies.

A person then holds a session with it: start a session, send a message, watch the answer, approve
a waiting tool call, come back later.

The host serves this by binding Tether (ADR-022). Tether's engine runs the turn, Tether's journal
holds the session, and Tether's web API is the HTTP surface.

**"Workflow" here means an agent workflow:** a declared agent and its states. It is not a UMF
record workflow (ADR-020), in which an enrolled record moves through effects. The two are separate
and do not share a declaration.

## Scope and Boundaries

- **In scope:**
  - the agent workflow declaration and how it becomes a Tether `AgentSpec`;
  - workflow states and their enforcement;
  - the store binding;
  - mounting Tether's web API;
  - policy composition;
  - audit.
- **By reference to Tether:** turn semantics, stop reasons, approval states, resume, recovery of an
  interrupted turn, follow and replay (Tether CONTRACT-002 and CONTRACT-003). A Tether pin change
  that alters them is a version change here.
- **Out of scope:**
  - MCP tools;
  - skills and context-scope registries (an application uses Tether provider hooks directly until
    a state needs them);
  - the evaluation runner, beyond naming the case file;
  - multi-replica streaming.

## Normative Surface

### Agent workflow declaration

Interface `{id: batten.agent, version: '1'}`. Settings hold a list of agents:

| Key | Rule | Becomes |
| --- | --- | --- |
| `id` | `[a-z][a-z0-9-]{0,62}`, unique per application | `AgentSpec.id` |
| `version` | semver | `AgentSpec.version` |
| `title` | 1–80 characters | `AgentSpec.title` |
| `instructions` | text, or a file in the application artifact | `AgentSpec.instructions` |
| `alias` | a declared `batten.model` alias (CONTRACT-024) | `AgentSpec.model` |
| `tools` | tool entries, each an operation plus description and schema (CONTRACT-032) | `AgentSpec.tools` (names) |
| `max_steps` | ≥ 1, at most the operator ceiling | `AgentSpec.max_steps` |
| `approval` | `auto` or `manual` | Tether session approval |
| `roles` | roles allowed to start a session; empty means every admitted person | policy |
| `states` | ordered list (below); optional | the batten state provider |
| `evals` | a JSON Lines file of cases in the artifact; optional | the evaluation runner |
| `ext` | free JSON for the application's own provider hooks | `AgentSpec.ext` |

`AgentSpec.ext["batten.states"]` carries the digest of the normalized state table. Tether pins the
spec on the session, so a session keeps the states it started with.

Each agent is a ledger request `agent/session/<agent>`, carrying its alias and step limit. Each
tool is a ledger request `agent/tool/<agent>/<operation>`.

### Workflow states

A state is a stage of the conversation. While it holds, its tools and its prompt section apply.

**Declaration.** `states` is an ordered list of at most 8 entries:

| Key | Rule |
| --- | --- |
| `id` | `[a-z0-9]+(-[a-z0-9]+)*`, unique |
| `title` | 1–80 characters; shown in the prompt and in audit |
| `when` | fact names that must all be true. The first state has none and holds when nothing later does |
| `tools` | the tool names this state offers, a subset of the agent's `tools` |
| `prompt` | text or a file; appended to the instructions while the state holds |

**Admission** refuses:
- more than 8 states, or a duplicate id;
- a `when` on the first state;
- a later state whose `when` does not include every fact of the state before it;
- a fact that is not registered;
- a state tool outside the agent's tools;
- an agent tool that no state offers.

**Facts.** A fact is a named boolean the application computes. The model can never set one.
- The application registers each fact with the binding as an async function:

  ```text
  fact(context) -> bool
  ```

  `context` gives the actor, the session id, the session's held scope, and read-only `query`
  access to the application's non-mutating operations as the session's actor.
- A fact must finish within Tether's hook timeout.
- A fact that raises, times out, or returns a non-boolean fails the step closed:
  `provider_error` in Tether, `state_unavailable` in audit.

**Resolution.** The current state is the last declared state whose `when` facts all hold. Facts
are recomputed at the start of every model step and again before every tool dispatch.

**Transitions** are not declared separately; a transition happens when the facts change:
- a fact becoming true moves the session forward;
- a fact becoming false, for example because a record changed, moves it back to an earlier state.

This keeps every state reachable only through data the host and the application control. A change
of state between steps writes a `state_entered` audit frame with the state id.

**Enforcement.** A batten provider (Tether `BaseProvider`) implements three hooks:
- `prompt_section`: the current state's title and prompt;
- `hidden_tools`: the agent's tools minus the current state's tools, so the model is not offered
  them;
- `before_call`: recomputes the state and refuses a call to a tool the state does not offer, with
  `Refusal("state_tool_not_offered")`.

Tether only removes hidden tools from the request (`tether/engine/providers.py`). The dispatch
check is batten's, and it is what makes the state binding hold if a model names a hidden tool
anyway. An agent with no `states` gets none of these hooks.

### Store

- Tether's PostgreSQL store lives in a schema of its own (default `batten_agent`), with an owner
  and a runtime role, migrated by a provisioning identity, never at startup (ADR-021).
- A host with more than one instance must use a store with fenced leases.
- Tether's in-memory store is for tests, and for a host that declares itself single-process and
  volatile.
- Application records hold no session state. They may keep a session id the application wants to
  list.

### HTTP

- The host mounts `tether_web_api.create_api(clients=..., authenticator=..., settings=...)` under
  `/apps/<slug>/api/agent`. That serves:
  - `GET` and `POST /sessions`;
  - `POST /sessions/{id}/turns`;
  - confirmations, resume, cancel and close;
  - `GET /events` (SSE).
- The batten `Authenticator.actor_for(request)` returns the actor the host's gate already
  resolved: the signed-in session, an exact `Origin` on non-GET requests, and `x-batten-actor`,
  which can only refuse (SD-009 section 2). A request the gate refused never reaches the API.
- `ApiSettings.allowed_origins` is the host's own origin. The prefix and the limits come from
  operator settings.
- Tether's client enforces owner-only reads. A foreign session reads as not found.

### Policy composition

Tether's `Policy.authorize` is one batten function (`BattenPolicy`). The batten provider handles
what Tether's request cannot name. The first refusal wins:
1. a request without a host actor (`denied`);
2. the permission ledger:
   - `model/alias/<alias>` on every model call (policy);
   - `agent/session/<agent>` at every model step (provider);
   - `agent/tool/<agent>/<operation>` at every dispatch (provider);
3. the agent's `roles`, at every model step (provider);
4. the application's `authorize(AgentRequest) -> bool` hook, when supplied:
   - for every Tether gate;
   - before every dispatch, with action `dispatch`, the agent, the operation and the validated
     arguments, so a record-level rule reads the record as the actor (SD-010 section 4);
5. deny on anything that raises.

A policy that raises is a denial. Without an application hook, what the ledger and roles allow is
allowed. The host gate and the operation's own identity check still apply at `Host.invoke`.

Tether keeps only its fixed policy reasons, so a policy refusal reads `policy_denied` or
`policy_unavailable` there. A provider refusal keeps the batten reason as `x.batten.<reason>`. The
audit frame carries the batten reason either way.

When the application declares resource entitlements (CONTRACT-035, proposed), batten installs their
check as this hook, ahead of the application's own. Otherwise resource rules belong to the
application's hook and to its row policies.

### Audit

The binding writes `Observations` frames for each:
- turn;
- model call;
- tool call;
- approval;
- state change;
- refusal.

Each frame carries:
- agent, session, turn, invocation, actor and state id;
- outcome, stop reason and token counts.

Frames never carry message, argument, result or reply text.

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Invalid declaration or state table | admission | `invalid_declaration` |
| Unregistered fact | admission | `unknown_fact` |
| Agent or tool not approved in the ledger | session start or call | `permission_unbound` |
| Tool not offered by the current state | dispatch | `state_tool_not_offered` |
| Fact failed | step | `state_unavailable` |
| Turn already running | Tether | `turn_in_progress` |
| Store unavailable at start | host | `capability_unavailable` |

## Conformance

These are CI tests with Tether's scripted model, on the approval desk (SD-010).
1. A turn lists and reads requests and answers. It ends `final`, and `/events` replays it.
2. A looping script stops at `max_steps`.
3. Each policy layer refuses, and the model sees a typed denial.
4. Under `manual`, `decide` waits. Approve continues, and decline yields `declined`.
5. **States:**
   - with no pending request, the model is not offered `decide`;
   - a scripted call to `decide` is refused `state_tool_not_offered`, and no invoke happens;
   - after another person submits a request, the next step offers `decide` and the prompt section
     changes;
   - after the decision, the session returns to the first state;
   - every state change is audited.
6. A failing fact ends the step with `state_unavailable` and offers no tool.
7. A turn killed mid-step is recovered as `interrupted` (native PostgreSQL).
8. Audit frames contain no message, argument or result text.

## Who needs it

- An approval-desk assistant that offers `decide` only while a request awaits the signed-in
  reviewer.
- Any assistant whose next safe action depends on what has already happened in the record or the
  session.

## Open Questions

1. Is a turn a mounted Tether route (this contract), or should CONTRACT-001 gain a long-running
   operation kind?
2. Should a fact also see the session's committed tool results, or only the held scope and
   queries?