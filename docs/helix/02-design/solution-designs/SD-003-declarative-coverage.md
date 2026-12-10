---
ddx:
  id: SD-003
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-005
      kind: informed_by
    - id: CONTRACT-030
      kind: informed_by
---

# SD-003: Declarative coverage for an 80th-percentile application

**Status**: Survey and plan. Nothing here is built unless it says so.

**The bar**: an author declares a typical business application, with records and CRUD, forms,
workflows, a chat assistant and a graph of relationships, **without a line of code**.
Procedural hooks are the escape hatch for the last 20%, not the way capabilities are used.

This note maps each part of that bar to who owns it, what exists in this repository, and what is
missing. It reads this repository only. UMF and ux-builder are upstream and were **not** read for
this note, so their rows say what the repository's own documents claim.

## Coverage today

| Part | Owner (per architecture and CONTRACT-003/005) | Exists here | Missing for the bar |
| --- | --- | --- | --- |
| Records and CRUD | UMF models; Batten generates operations and runs them against tables | A UMF model drives typed operations, identity, roles, audit and table execution; two example apps run it | Nothing known for plain CRUD; relationships and pagination are in the generated provider |
| Forms, wizards, collections | ux-builder owns design and layout; Batten binds controls to operations (CONTRACT-005, FR-40) | An approval-desk renderer and a UI binding contract (proposed) | Whether a form or wizard can be generated from the model with no code is unverified; the binding contract is proposed, not built as a vocabulary |
| Workflows | UMF saga vocabulary and executors, upstream; "Batten supplies binding only" | UMF 0.10.8 (pinned here) has only a saga; UMF 0.10.13 and later has `umf.workflow` for enrolled records with effects, guards, pauses and events, which Batten has not adopted (ADR-020) | The consumer side (clock, scheduling, effect dispatch, state), a pin upgrade, and an answer for human-started, role-gated transitions, which UMF workflow does not describe |
| Behavior after a change (notify, publish, start a job, index) | Batten extension vocabulary | Capabilities exist and are approved in the ledger, but are reachable only from a hook | CONTRACT-030 (effects), proposed |
| Chat | Batten capabilities over a declared construct | The AI model, messaging, realtime and vector capabilities exist separately | A declared conversation: model alias, instructions, the operations it may call as tools (model-started writes need approval, FR-9), threads stored as records, streamed to the browser. None of it exists |
| Graph | Batten graph capability; Truss as a provider later | A declared graph with typed nodes and edges, atomic apply, history | A declared mapping from records and relationships to nodes and edges kept in sync, and graph reads exposed as operations. Neither exists; today a hook calls `apply` |

## What this changes about CONTRACT-030

Effects are one slice: "after a change, do this with a capability". They are necessary and they
are not the bar. As drafted they exclude exactly what chat and graph need (a model call whose
result feeds something, a graph write derived from a record). Version 1 stays narrow on purpose,
but its design must leave room for those, so it should be revised against the constructs below
before anyone builds it.

## Constructs the bar needs, owned by Batten

1. **Effects**: record change to capability action (CONTRACT-030).
2. **Projections**: a declared, one-directional sync from records and relationships to graph
   nodes and edges, or vector items, or a realtime channel. A projection is derived state: it can
   be rebuilt from the records and is never a source of truth. It uses the same ledger requests.
3. **Conversations**: a declared assistant over a model alias, with instructions, a set of
   declared operations it may call as tools, threads kept as ordinary records and delivery over
   realtime. Read tools run as the person; write tools need the person's confirmation (FR-9).
4. **Workflow binding**: the engine is upstream or not yet chosen. Batten's part is to run it as
   the caller, gate steps by role through existing identity, start timers through the jobs
   capability, and notify through effects.

## How to get this right

Define the target before designing more vocabulary. Write one reference application, a small
case tracker with records, a review workflow, forms, an assistant over the cases and a graph of
who is linked to what, as a declaration only. Each construct is then justified by something that
application cannot otherwise do, and the application itself is the acceptance test: when it runs
with no code on the local and Databricks hosts, the bar is met. The declarative capability lab
(`examples/capability-lab`) already declares the capability settings and can grow into it.

## Decisions needed

- Workflow: use `umf.workflow` and be its consumer ([ADR-020](../adr/ADR-020-workflows-use-umf-workflow-declarations.md)); upgrade the UMF pin; decide how human-started, role-gated transitions are declared.
- Whether effects, projections and conversations are one Batten vocabulary or are proposed to
  UMF as actions and rules.
- The reference application's scope, since it fixes the first versions of the vocabulary:
  proposed in [SD-004](SD-004-reference-application.md).
