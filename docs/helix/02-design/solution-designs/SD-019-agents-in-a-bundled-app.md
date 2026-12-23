---
ddx:
  id: SD-019
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-022
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: CONTRACT-015
      kind: informed_by
    - id: CONTRACT-006
      kind: informed_by
    - id: SD-010
      kind: informed_by
    - id: CONTRACT-037
      kind: informed_by
    - id: CONTRACT-039
      kind: informed_by
    - id: SD-007
      kind: informed_by
---

# SD-019: Agent sessions in a bundled app

**Status**: Proposed. Nothing in it is built. Files a person attaches to a turn, which an earlier
version of this record also covered, are left to a later design (section 5).

## 1. Why

Batten already has an agent. ADR-022 makes Tether the loop, CONTRACT-024 streams its model calls
through a declared alias, CONTRACT-032 turns declared operations into tools, and CONTRACT-033 declares
agents, keeps sessions and mounts Tether's API with its `/events` stream. This record designs none of
that again.

The first consumer is UX Builder Studio, whose App Expert streams replies and runs tools from its own
Node worker, with a realtime server backed by Redis. The studio's backend is a bundled app with
TypeScript hooks (CONTRACT-015, SD-007), and **a bundled app can't declare an agent**. It may declare
storage, secrets, connections and a directory. Any other capability refuses start.

## 2. What does not change

- Tether owns turns, approvals, resume, cancel and `/events` (ADR-022).
- A tool is a declared operation through the host's gate, with the same audit and idempotency as a
  browser's call. One answered by a TypeScript hook is a tool like any other.
- A model call goes through an alias, with its budget, grant and identity mode (CONTRACT-024).
- Text streams only from the process that runs the turn (ADR-022).

## 3. Design

### 3.1 What a bundled release may declare

`capabilities.json` may also hold:

- `batten.model` aliases (CONTRACT-024);
- `batten.agent` settings (CONTRACT-033): agents, their tools and states.

Instructions and prompt files are members of the release, so the manifest pins them by digest. The
bundled host binds aliases from the operator's profile layers, as it binds secrets and connections.
It keeps the agent store in a schema of the app's own cluster, as `LocalRuntime` does for an
application that names one, and mounts Tether's API at `/api/agent`.

This widens what a release admitted by digest can do: it can spend the operator's model budget and
call its own operations in a loop. The bounds are the operator's: an alias with no binding refuses
start, every alias has a budget, and an agent's `max_steps` stays under the operator's ceiling.

### 3.2 What admission refuses

- a tool naming an operation the bundle doesn't declare;
- **a tool naming a person-only operation** (CONTRACT-037 rule 6), with `invalid_declaration`,
  detail `person_only`;
- an alias with no binding, or an agent naming an undeclared alias;
- an agent store that was not provisioned at `--init` or `--readmit`;
- `batten.mcp` settings (section 3.3).

The person-only check exists in `batten.agent` and `batten.tether`. But a bundled app can't declare a
person-only operation today: the host builds each operation without the flag, and mounts no presence
routes. So nothing is missed now. The change that lets a release declare one must carry the flag into
the operation agent admission reads, and this design's tests hold a case for it.

### 3.3 MCP, decided in the same amendment

A bundled app declaring an MCP catalog would be the same change to CONTRACT-015. But no host serves
MCP from a declaration yet (CONTRACT-039, "Not built"), so an accepted catalog would do nothing.
Recommended: the amendment names `batten.mcp` as refused, and it becomes admissible in the slice that
makes the hosts serve it. An agent and a catalog can then share one tool entry (CONTRACT-039, open
question 2).

### 3.4 What the studio stops needing

- **Its Redis-backed realtime server for replies.** A turn's events come from `/events`.
- **Tools answered by the person's own page.** The page and the agent call the same operations.
- **Its own store of messages.** It keeps each session's id, title and scope in its records.

It keeps its own handling of attached files until section 5's design exists, so the App Expert can't
move in full on this record alone.

## 4. Alternatives considered

- **Keep the App Expert outside Batten.** Its model calls, budget and audit would stay around the
  gate, which moving the backend is meant to end.
- **Run agents only in applications composed in code.** That needs no change to CONTRACT-015, but the
  studio's backend is a release, and its tools are the release's operations.

## 5. Left for a later design: files a person attaches

It needs its own record because it rests on Tether and adds untrusted input. What is known:

- **Tether carries references, not bytes.** At the pinned 0.4.2 a turn's input and a tool's output have
  `attachments` of type `AttachmentRef` (`tether.types`). The model adapter puts only their metadata in
  the prompt, as text, and never fetches the bytes (`tether.runtime.pydantic_ai.attachments`).
  CONTRACT-033 says nothing about them.
- **A file is untrusted input to a model that can call tools.** A PDF can carry instructions, and the
  tools are real operations. Recommended bound: in a session with an attachment, every effectful tool
  asks first, whatever the agent's `approval` says.
- **The bytes leave the host for the model's provider.** Recommended: the alias's grant names the media
  types it may receive, so the operator approves them.

Requests to Tether that design would start from. ADR-022 sends each upstream. None is filed here:

1. a model adapter that passes an attachment's bytes, from a store the host supplies, in the form the
   provider accepts;
2. a refusal before the turn starts for a media type the model can't take;
3. approval that can depend on the session having an attachment.

## 6. Slices

1. A bundled app declares aliases and agents on the local host. Tests: CONTRACT-033's conformance
   cases on a bundled app; a tool answered by a TypeScript hook; each refusal in section 3.2.
2. The Databricks host. This is far off: it refuses a bundled release that carries hooks or capability
   settings today (CONTRACT-015), and hooks there are SD-007 slice 3.

## 7. Open questions

1. **Should a bundled app run agents at all?** CONTRACT-015 limits the bundled worker to an explicitly
   trusted local profile. Recommended: yes, on the local host, within the bounds of section 3.1. The
   agent reaches nothing the release's own operations don't.
2. **Should `batten.mcp` be admitted in the same amendment?** Recommended: named and refused, until a
   host serves it.
3. **Should attachments be a separate design?** Recommended: yes, after Tether answers the first
   request in section 5.

Two further needs of the App Expert are requests to Tether, not Batten decisions, and are not filed
here: a last step that may not call a tool when a turn has used its steps, and a stop reason that asks
the person to choose between options.
