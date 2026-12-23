---
ddx:
  id: ADR-020
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-030
      kind: informed_by
    - id: SD-004
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
---

# ADR-020: Workflows use UMF's workflow declarations; Batten is the consumer

**Status**: Proposed. Design only. This replaces an earlier draft of the same number that
proposed a Batten-invented state-machine vocabulary. That draft was written against UMF 0.10.8,
which has no workflow language. UMF 0.10.13 added one. The repository now pins UMF 0.10.21
(`pyproject.toml`), and `umf.workflow` imports from Python (see "Python access, checked at
0.10.20"), so adoption is no longer blocked.

**Scope.** A workflow here is a UMF record workflow: an enrolled record moving through effects,
guards and pauses. An agent workflow (a declared agent whose states decide its tools and prompt) is
a different thing, specified in CONTRACT-033. The two share no declaration.

## Problem

The reference application (SD-004) needs workflows. The first draft concluded that UMF offered
only a sequential saga, and proposed a Batten vocabulary. That was wrong about UMF's current
state, and the vocabulary should come from UMF.

## What UMF provides

`umf.workflow` 0.1.0 (UMF 0.10.13 and later; this repository pins 0.10.21). From UMF's own contract
(CONTRACT-910) and guide:

- A workflow describes how an **enrolled record** moves through typed **effects, guards, pauses
  and exits**, with typed **run state** and routing on declared **effect outcomes**.
- Steps are effects, run-state updates (`set`, `assign`, `increment`), branches (first true case
  or a required `else`), pauses and exits; the step graph must be acyclic and every maximal path
  ends at an exit.
- Guards use a closed predicate set over the record and the run state.
- Waits are exact elapsed spans (`for`) or an instant (`until`). The opt-in **correlated** profile
  lets a declared event end a wait early, matched on event type, typed key and enrollment.
- Effects are external actions bound by identity and a revision pin, with an identity recipe, a
  durably recorded send intent before any provider call, declared outcomes (accepted, failed,
  retriable, unknown, timeout) and rules for retry, suppression and caps.
- **Consumers own execution**: the clock, scheduling, effect dispatch, durable state and
  authorization. UMF owns the declaration, validation and pure decisions over supplied state.

That is Batten's position exactly: UMF declares, Batten runs it under the operator's approval.

## Decision

1. **Adopt `umf.workflow` as the workflow language.** Batten does not define a workflow
   vocabulary. The earlier `batten.workflow` proposal is withdrawn.
2. **Batten is the consumer UMF describes**: it supplies the authorized record snapshot, the
   clock, scheduling through the jobs capability (CONTRACT-020), effect dispatch through the
   capabilities, and durable enrollment and run state in the application's database.
3. **Effects follow UMF's model.** CONTRACT-030 must be reconciled with UMF's typed external
   effects (action identity, revision pin, durable intent, outcomes) rather than invent a second
   effect language. Each bound effect is a permission request in the ledger, as in CONTRACT-030.
4. **Pin UMF 0.10.13 or later.** Done: `umf-core`, `umf-codegen` and `umf-access` are pinned at
   0.10.21.

## Fit with the reference application, and what is unverified

| Need (SD-004) | Fit | Open |
| --- | --- | --- |
| Escalate after the due date | A pause until the due time, a branch on resolved, a notify effect | Whether `until` can read a record field, or only a literal instant |
| Notify on assign and resolve | Effect steps | Whether a record change enrolls a workflow without code |
| Manager approval | A correlated wait for an approve or reject event, with a timeout | Who may emit the event is Batten's authorization, via roles on the operation |
| Return to in progress on rejection; reopen | The graph is **acyclic**, so a loop is a new enrollment | Whether that is acceptable; it makes a review round an enrollment, not a state |
| Role-gated, human-started status changes | Not part of UMF workflow: it has no roles and no human-started transitions | The gap: operations that emit the events, and how status relates to run state |
| History of transitions | Run state and effect outcomes exist | Whether they are queryable as records |

So UMF's workflow covers automated sequences, waits, escalation and event-driven continuation.
The human-driven part of a case (who may do what, in any order, repeatedly) is not what it
describes, and what Batten adds there is the open question below.

## Consequences

- No Batten workflow vocabulary or engine to design; the work is the consumer: enrollment,
  run-state and intent storage, the clock and effect dispatch.
- CONTRACT-030 is likely to shrink to the Batten side of UMF effects: binding actions to
  capabilities and the permission requests they imply.
- The reference application's workflow section needs rewriting around enrollments and events.
- Nothing is qualified: UMF says "host execution requires independent qualification".

## Python access, checked at 0.10.20

At 0.10.20 `import umf.workflow` works. It exposes `inspect_workflow`, `compile_workflow`,
`admit_workflow`, `create_workflow_engine` and the pure decision functions
(`match_workflow_guard`, `select_workflow_branch`, `prepare_workflow_effect`,
`register_workflow_wait`, `resolve_workflow_wait` and others).
[DocumentDrivenDX/umf#190](https://github.com/DocumentDrivenDX/umf/issues/190) was closed on
2026-12-04. Option 1 below is therefore met. Batten can validate, compile and decide workflows
with UMF's own code. What remains is the consumer work in Decision 2. The record of the earlier
check follows.

### Earlier check, at 0.10.15

Adoption was blocked on how Batten reaches UMF's workflow compiler. Checked against the
installed `umf-core` 0.10.15 wheel and UMF's source at tag `umf-v0.10.15`:

- `umf.workflow` does not exist in the Python package, and the native extension exposes no
  workflow function. UMF's guide says Rust provides `inspect_source` and `compile_source`, and
  the browser WASM SDK provides `createWorkflowEngine`.
- The Python consumer therefore cannot validate, compile or decide a workflow with UMF's code.
  Doing it in Batten would be a second implementation of UMF's semantics (closed predicates,
  elapsed durations, correlated waits, effect outcomes), which this decision exists to avoid.

Chosen: ask UMF for a Python binding (option 1), filed as umf#190 and since delivered. The
options considered:

1. Ask UMF for a Python binding of `inspect_source`, `compile_source` and the pure decision
   functions, and wait for it.
2. Call UMF from Python through its native CLI or the Node/Bun SDK (the repository already
   uses Bun). This adds a subprocess or runtime dependency to the host.
3. Admit and store workflow declarations in Batten now (the `batten.application` registration
   and its binding to operations, with no engine), and run them once 1 or 2 exists.

## Open questions

- How human-started, role-gated transitions are declared. Candidates: operations that emit the
  correlated events a workflow waits on, with roles on those operations; or a UMF extension for
  human steps (a question for UMF's owners).
- Whether an acyclic workflow with re-enrollment is enough for rejection and reopen.
- Whether a workflow can be started by a declared record change, or only by explicit enrollment.
