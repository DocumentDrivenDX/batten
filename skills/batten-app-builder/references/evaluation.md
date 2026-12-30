# Evaluation of a recorded build session

A coordinator agent was asked by the owner to "build a batten app". It ran two workers in separate worktrees of this repository: a local-model worker in `batten-app` and a Claude worker in `catshark`. A third worktree, `batten-workflow-demo`, was never used.

## Outcome

- The Claude worker added a `digest` CLI command to the approval desk, with FEAT-010, US-008, TD-007 and PRD FR-49. A category field followed later.
- The local-model worker aborted twice on a memory guard and left no change.
- The owner asked for a `.bab` bundle, a web UI and "much more complex" in turn. None was in the first brief.

## Findings

| Decision | What happened | Source that decides it |
|---|---|---|
| App shape | Never decided; the worker extended the example. | ADR-024 decision 3, CONTRACT-015 |
| Host profile and lock | Never raised. The local host skips the lock check. | ADR-023, ADR-024, ADR-025, ADR-027 |
| Data | Reused the approval model on PostgreSQL 18. Right. | ADR-016 |
| Model change | A script edited the UMF model, then the desk was re-initialised. | `hosting-local.md` re-admission rules |
| Authorization | Inherited from the desk; never stated. | `hosting-local.md`, `hosting-identity.md` |
| Workflows | Offered as a platform feature. | ADR-020 is Proposed; no package uses `umf.workflow` |
| UI | The spec called a web page a non-goal; the owner wanted one. | ADR-015 |
| Local testing | Real local PostgreSQL. Right in kind; no stand-ins used. | SD-046 section 4 |
| Packaging | `.bab` guessed to mean a database. | CONTRACT-015 |

## Where time went

1. Two workers ran the same brief.
2. The coordinator asked the owner questions that `ROADMAP.md` and the guides answer.
3. Much of the Claude worker's session built a CLI the owner did not want.
4. `submit` returned `invalid` until a replay key was added, and the output did not say why.
5. `scripts/check.py` failed at `ty check` with 89 diagnostics and was reported without a comparison to `main`.
6. The worker said the web UI was running; it was the existing desk.

## What a guide should say first

- Ask: new app or extension, CLI or web, local or Databricks.
- State the hard rules: no added packages, one lock per profile, Python 3.11 on Databricks, one Python process per host, stand-ins instead of a workspace.
- Say what is unbuilt: workflows, Truss on a host, declarative UI.
- Define `.bab` and name the preparation command.
- Require a replay key on changing operations and a declared authorization on every action.
- Baseline `scripts/check.py` on `main` before reporting a failure.
