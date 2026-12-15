---
ddx:
  id: SD-010
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: FEAT-002
      kind: derived_from
    - id: ADR-022
      kind: derived_from
    - id: CONTRACT-024
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: ADR-021
      kind: informed_by
---

# SD-010: Tether agent execution in batten

**Status**: Accepted. Slices 1 to 5 are built. The desk page (`web/assistant.html`) renders the
conversation from Tether's history after each turn and follows `/events`; its browser test runs
the assistant on the fabricated desk model, not a live one. It is the build plan for
ADR-022, CONTRACT-032, CONTRACT-033 and the amendment to CONTRACT-024.

## 1. Scope

- **Proof app.** The first agent runs in an existing example, the approval desk
  (`examples/approval-desk`), on the local host with pgserver. No new example app is built until
  one is needed.
- **The assistant.** It lists and reads requests and offers `decide` only while a request awaits
  the signed-in reviewer. `decide` is behind approval.
- **In:**
  - the `batten.tether` binding;
  - model access through an alias;
  - operations as tools;
  - workflow states;
  - the mounted Tether web API;
  - a minimal page in the desk;
  - an evaluation runner;
  - the Tether PostgreSQL store.
- **Out:**
  - MCP;
  - multi-replica streaming;
  - Databricks;
  - skills and context registries;
  - a standalone document example.

## 2. Slices and acceptance

Each slice ends with a check CI runs:
- **unit** is the `check` job;
- **native** is `pytest -m integration` on pgserver, in a directory listed in
  `.github/workflows/ci.yml` line 80;
- **browser** is `bun run test:native`.

| # | Slice | Records | Accepted when |
| --- | --- | --- | --- |
| 1 | Model through an alias, for Tether | CONTRACT-024 amendment | unit: tool and stream calls through the binding are refused without a `model/alias` grant, charged to the alias budget, audited without text; `complete` and structured output unchanged |
| 2 | Operations as tools | CONTRACT-032 | unit and native on the approval desk: CONTRACT-032 conformance 1–5 |
| 3 | Binding, states and store | ADR-022, CONTRACT-033 | unit (in-memory store) and native (PostgreSQL store): CONTRACT-033 conformance 1–8 on the approval desk, including the state-gated test (5) |
| 4 | Mounted API and page | CONTRACT-033 HTTP | browser: a streamed answer appears in the desk; a reload resumes from `/events`; another person's session is not found; an actor change is refused |
| 5 | Evaluation runner | ADR-022 open question 1 | native: the desk's JSON Lines cases pass on a replayed, fabricated cassette; cases that need a live model are listed and skipped |

**Dependencies:**
- slices 1 and 2 start at once;
- 3 needs both;
- 4 and 5 need 3.

**Effort:**

| Slice | Engineer-days |
| --- | --- |
| 1 | 3 |
| 2 | 4 |
| 3 | 10, plus 0–3 for upstream Tether changes |
| 4 | 4 |
| 5 | 3 |
| **Total** | about 25 |

## 3. Workflow states in the desk

The assistant declares two states:
- `review`: no `when`; tools `list`, `get`;
- `decide`: `when: [awaiting_me]`; tools `list`, `get`, `decide`; a prompt section saying a
  decision needs the reviewer's approval.

The fact `awaiting_me` is registered by the desk. It calls `list` as the session's actor and is
true when a request in state `pending` is visible and not owned by the actor.

The test (CONTRACT-033 conformance 5):
1. With no pending request, the model is not offered `decide`. A scripted call to it is refused,
   and no invoke happens (CONTRACT-033 conformance 5 says how).
2. Another person submits a request. On the next step the state is `decide`, and the prompt
   section is present.
3. The reviewer approves the scripted `decide`. The row changes once.
4. On the next step `awaiting_me` is false, and the session is back in `review`.
5. The audit shows both state changes.

## 4. Resource scope: resolve it from data

A tool that names one record by id must be scoped by the record itself, not by an input the model
supplies.
- `get(id)` takes only an id. Any rule such as "only requests this person may see" is enforced by
  the operation's own row policy, which reads the row.
- An application that pins a session to a scope, for example one collection, does the following
  in its `authorize` or `before_call` hook:
  1. resolves the record's actual scope by reading it as the actor;
  2. compares that with the scope the session holds;
  3. refuses on a mismatch.
- It does this on every call, so a revocation between two calls takes effect at the second.
- A record the actor cannot read and a record outside the scope are refused the same way, so the
  answer does not reveal which records exist.

The desk has no pinned scope. Its rule is the row policy. The test still checks that `get` on a
request the reviewer cannot see returns a typed denial and no row text.

## 5. Package layout

| Path | Contents | May import |
| --- | --- | --- |
| `packages/batten-tether/src/batten/tether/` | Model port over an alias, policy composition, tool derivation, state provider, audit sink, store binding, authenticator, API mount | portable batten, `tether`, `tether_web_api` |
| `examples/approval-desk` | Agent declaration, the `awaiting_me` fact, page changes, evaluation cases | public batten packages |
| `tests/agent/` | Unit and native tests | everything |

- `scripts/boundary_model.py` gains the new wheel's owner. Portable core never imports Tether.
- `scripts/public-api.json` lists the new public names.

## 6. Composition

The local host builds the binding from the application's `batten.agent` settings and the existing
`ModelBindingConfig` (`packages/batten-local/src/batten/hosting/local/__init__.py` lines 113 and
215). No new model configuration type is added.

The binding:
1. builds a Tether client provider and the PostgreSQL store from the stores schema settings;
2. mounts `tether_web_api.create_api` under `/apps/approval-desk/api/agent`, with the batten
   authenticator and the host's exact origin.

## 7. Qualification

- **unit:** the binding with Tether's in-memory store and scripted model.
- **native:** the Tether PostgreSQL store on pgserver: lease, recovery and restart.
- **browser:** the desk page.

A provider that has passed only against doubles is not claimed as qualified. Databricks is a later
design.

## 8. Risks

- The binding is untested against Tether 0.3.2, and its extension points may need an upstream
  change.
- Tether's browser packages are pre-release, so the page may use the HTTP API directly.
- Provisional text streams only in the owning process, which is fine on one local process.
- A scripted model makes cases pass by construction. Cassettes are recorded once from fabricated
  data, and live-model cases stay manual.