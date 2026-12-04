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
---

# ADR-020: Workflows are declared state machines over records, run as ordinary operations

**Status**: Proposed. Design only; no code.

## Problem

The reference application (SD-004) needs a business workflow: a case moves through states, each
move is gated by role, a manager approves or rejects with a reason, and an overdue case escalates.
The architecture says UMF owns saga semantics and "no native saga engine is selected". This
records what was found and what to do.

## What UMF provides

The installed UMF (0.10.8) ships a saga vocabulary, `umf.actions.saga` 0.1.0, described as
"sequential saga declarations; host execution requires independent qualification". A saga is a
list of steps; each step names an action, its input bindings and a compensation. Registration
"grants no execution authority". That is a transactional sequence of actions with undo, in the
sense of a distributed transaction. It has no states, no roles, no waiting for a person, no
timers and no branching. It does not describe a case moving through review, so it cannot be the
workflow engine. It can still be useful later for a transition that must do several things or
none (see Consequences).

## Decision

1. **A workflow is a declared state machine over one status field of a record.** The declaration
   lists states and transitions. It is a Batten extension vocabulary, `batten.workflow` 0.1.0,
   shaped so it could be proposed to UMF as an action and rule vocabulary.
2. **Each transition is an ordinary mutation operation.** The host generates an operation per
   transition, for example `case.start-work`. It runs through the same admission, identity, audit,
   permission requests and table execution as every other operation. There is no separate engine
   process, queue or store.
3. **State lives in the record.** The current state is the record's status column, so lists,
   filters, row scope, CRUD and the graph projection all see it, and it is exactly as durable
   and as available as the application's data. A transition changes the status and appends a
   transition record, both in one commit, guarded by the record's version so two concurrent
   moves cannot both win.
4. **A transition declares**: `from` (one or more states), `to`, the roles that may take it, an
   optional guard, inputs it requires (for example a rejection `reason`), and the effects it
   fires (CONTRACT-030) after it commits. The guard is the same closed reference set as effects:
   equality and membership tests over the record, the inputs and the actor, never code. A
   separation rule, "the actor must not be the requester", is a guard, not a special case.
5. **Waiting for a person is just a state.** `in review` waits because nothing moves it until a
   manager takes `resolve` or `reject`. No process is held open.
6. **Timers use the jobs capability.** A transition may declare `after: <duration or date field>`
   in a state. The host derives a schedule (CONTRACT-020) that finds records in that state past
   the time and takes the transition as the declared system role. Escalation is such a
   transition; it fires once because it leaves the state.
7. **History is the engine's own record.** The transition record (record, from, to, actor,
   time, inputs the transition declared to keep) is appended with the status change. It is not an
   effect, so CONTRACT-030's inability to write records does not matter here.
8. **Every part is a permission request.** The workflow derives requests for each system-role
   transition and each timer, in addition to the effects' requests, so an operator sees "this
   application will move cases by itself after the due date".

## Why this

### Over adopting an external engine (Temporal, Step Functions, Databricks Workflows)

It would split state between the application's database and the engine, add a service that a
Databricks app cannot host, and put an engine's own authorization beside the ledger. Databricks
Jobs remains the timer backend through the jobs capability.

### Over waiting for UMF

The upstream vocabulary is a transaction sequence, not a business workflow, and nothing indicates
a state machine is planned. Shaping the vocabulary so it can be offered upstream keeps that open.

### Over a hook per transition

It is the situation we are leaving: capability use through code, with no declarative review.

### Over a long-running instance per case

It needs a store of running instances, recovery, and versioning of in-flight cases. A state in a
column has none of those problems, and a case's state is visible to a plain query.

## Consequences

- No new runtime service. The engine is admission (validate the declaration) plus generated
  operations, so it runs wherever generated operations run, including the Databricks host once
  capabilities are wired there (SD-002).
- Changing a workflow with cases in flight needs a rule: removing a state that holds records is
  refused at admission of the new revision unless a migration names where those records go.
- A transition that must do several things atomically can reference a UMF saga later. That is an
  extension, not a dependency.
- Branching beyond guards (parallel approvals, N-of-M) is not in version 1. Two approvers is two
  states, each with its own role.
- Qualification: generated suites for every transition's success, role refusal, guard refusal,
  stale-version refusal and idempotent replay; for every timer's single firing; and for the
  removal of a state that holds records.

## Open questions

- Whether the declaration lives in `batten.application` or in its own vocabulary document, and
  the version policy for it.
- How a record gets its first state (an initial state per workflow, set at creation).
- Whether transition inputs are kept in the transition record by default or only when declared.
- Duration and calendar semantics for timers (business hours, time zones), which the jobs
  capability handles as IANA zones but a due date field does not.
- Whether the upstream UMF owners want a state-machine vocabulary instead of a Batten one.
