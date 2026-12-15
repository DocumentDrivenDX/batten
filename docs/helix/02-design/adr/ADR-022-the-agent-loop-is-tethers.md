---
ddx:
  id: ADR-022
  type: adr
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-003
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
    - id: CONTRACT-033
      kind: informed_by
    - id: SD-010
      kind: informed_by
---

# ADR-022: The agent loop is Tether's; batten binds it

**Status**: Accepted (#78). Built in `batten.tether` (SD-010 slices 1 to 5), except the desk page.

## Problem

An application on batten wants an assistant that:
- calls a model with tools;
- runs each tool call through the host's gates;
- waits for a person's approval;
- streams its answer;
- survives a restart in the middle of a turn.

The PRD already says batten uses Tether through its public surface, with "no duplicated ... agent
loop" ([prd.md](../../01-frame/prd.md) line 36). The architecture names Tether for agent execution
and durable sessions, and says `batten.tether` must not be "a second agent loop"
([architecture.md](../architecture.md) lines 97 and 184). CONTRACT-004 says a selected Tether
capability takes a host-supplied model binding.

None of them says which side owns the model call, the policy decision, the audit record, the
session store and the HTTP surface. This record decides that.

Tether 0.3.2 (`novirhiza-tether`, public) provides:
- a streaming, tool-calling model port with deterministic doubles (Tether CONTRACT-001);
- an engine with:
  - one policy decision point (`Policy`);
  - a step limit (`AgentSpec.max_steps`);
  - approvals bound to one invocation, edited approvals and resume;
  - provider hooks (`prompt_section`, `hidden_tools`, `before_call`) (Tether CONTRACT-002);
- an append-only session journal on PostgreSQL 18, with a fenced per-session lease and follow and
  replay (Tether CONTRACT-003).

`novirhiza-tether-web-api` 0.3.2 serves that client as HTTP:
- sessions, turns, confirmations, resume, cancel, close;
- an SSE `/events` stream.

It has **no authentication of its own**:
- `create_api(clients=..., authenticator=..., settings=...)` takes the embedding application's
  `Authenticator`, whose `actor_for(request)` returns the actor
  (`tether_web_api/auth.py`, `tether_web_api/factory.py`);
- `ApiSettings` carries the prefix, the allowed origins and the limits.

## Decision

1. **Tether is the only agent engine in a batten host.** Batten adds no loop, session journal or
   approval state. A turn, its steps, its stop reason, its pending approval and its recovery are
   Tether's.
2. **`batten.tether` binds Tether's ports to host capabilities.** It ships in its own wheel,
   `novirhyza-batten-tether` (ADR-003), the only batten package that imports Tether:
   - **Model:** Tether's `ModelPort` is served through a declared `batten.model` alias, so every
     model call passes the alias, budget, permission check and audit (CONTRACT-024 as amended).
   - **Policy:** Tether's `Policy` is composed as follows:
     - the permission ledger is the ceiling (CONTRACT-027);
     - then the application's `authorize` hook;
     - then deny.

     Tether's allow-all default is never installed.
   - **Tools:** declared operations become Tether tools (CONTRACT-032).
   - **Workflow states:** a batten provider enforces the declared states through Tether's
     `prompt_section`, `hidden_tools` and `before_call` hooks (CONTRACT-033).
   - **Audit and trace:** Tether's `AuditSink` and `Tracer` write to the host's `Observations`.
   - **Store:** Tether's PostgreSQL store lives in a schema of its own, owned and migrated as
     ADR-021 describes.
3. **The HTTP surface is Tether's web API, mounted by the host.** The host mounts
   `tether_web_api.create_api` under the application's prefix:
   - with a batten `Authenticator` whose `actor_for` returns the actor the host's gate already
     resolved;
   - with `allowed_origins` set to the host's exact origin.

   Batten does not rewrite the routes.
4. **Portable core never imports Tether.** `scripts/boundary_model.py` keeps Tether and its
   pydantic dependencies inside `novirhyza-batten-tether`.
5. **Batten pins one Tether release** and qualifies the binding against it (SD-010). A change
   batten needs goes upstream to Tether.

## Why We Chose This

| Option | Why not |
| --- | --- |
| A batten session and turn owner | It duplicates a qualified library and contradicts the PRD and `architecture.md:184`. |
| Each application runs its own loop in a hook | The hook deadline (`packages/batten/src/batten/runtime/__init__.py:101`) cuts long turns, and every application would re-solve approvals, resume and streaming. |
| Tether owns model access and policy too | Model calls would bypass batten's alias, budget and ledger. |
| Batten writes its own session routes | Tether's web API already takes an injected authenticator and origin list. A second set of routes would drift from Tether's client packages. |

## Consequences

- Batten's work is:
  - the binding;
  - the model path through an alias;
  - tool derivation;
  - the state provider;
  - mounting the API.
- A Tether release becomes a pinned dependency with its own qualification. Distribution names
  differ (`novirhiza-` for Tether, `novirhyza-` for batten) and must be spelled exactly in lock
  files.
- Tether streams provisional text only in the process that owns the turn. A host with several
  replicas needs sticky routing for a session's events until Tether offers a relay.
- Tether's browser packages are pre-release (`0.2.0-dev.0`). A batten page may use the HTTP API
  directly until they are released.

## Who needs it

Every batten application with an assistant. The first is an approval-desk assistant that lists
and reads requests, with `decide` behind a person's approval (SD-010).

## Open questions

None. Resolved while building:

1. **The evaluation runner (former open question 1)** is a thin batten one,
   `batten.tether.run_cases`, over Tether's testing package: Tether's `ReplayModel` replays a
   fabricated cassette recorded once with Tether's `RecordingModel`, and batten runs each JSON
   Lines case as one turn in a new session of the application's `AgentRuntime`, checking the
   stop reason, the tools offered and called, and the reply text. Tether's testing package has
   no case runner; batten's adds no model or loop of its own. Cases marked `"model": "live"` are
   listed and skipped.