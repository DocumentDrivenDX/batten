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
---

# SD-019: Agent sessions in a bundled app, with files a person attaches

**Status**: Proposed. Nothing in it is built.

## 1. Why

Batten already has an agent. ADR-022 makes Tether the loop. CONTRACT-024's amendment routes
streamed, tool-calling model calls through a declared alias, including calls made as the
signed-in person. CONTRACT-032 turns declared operations into tools. CONTRACT-033 declares
agents and their states, keeps sessions in Tether's store, and mounts Tether's web API with
its `/events` stream. SD-010 built all of this on the local and Databricks hosts. So
**streaming a model's reply and running tools are designed and built.** This record doesn't
design them again.

The first consumer is UX Builder Studio. Its App Expert streams a model's reply, runs tools
and keeps conversations. It runs today on its own Node worker, with a realtime server backed
by Redis. Moving it onto Batten's agent leaves two gaps:

- **A bundled app can't declare an agent.** The studio's backend is a bundled app with
  TypeScript hooks (CONTRACT-015, SD-007). A bundled release may declare storage, secrets and
  connections. Any other capability refuses start, including `batten.model` and
  `batten.agent`.
- **A person can't attach a file to a turn.** The App Expert takes the files a person
  attaches (a spreadsheet, a PDF, a screenshot). It gives them to the model with the message
  and keeps them with the conversation. Tether's turns carry `AttachmentRef`s, but
  CONTRACT-033 doesn't say where the bytes live, who may attach them, or how they reach the
  model.

## 2. What does not change

- Tether owns turns, approvals, resume, cancel and `/events` (ADR-022). Anything the studio
  needs from the loop itself goes upstream to Tether.
- Tools are declared operations through `Host.invoke`, with the same gate, audit and
  idempotency as a browser's call (CONTRACT-032). An operation answered by a TypeScript hook
  is a tool like any other.
- Model calls go through an alias, with its budget, ledger grant and identity mode
  (CONTRACT-024).
- Text streams only from the process that runs the turn. That is a known limit (ADR-022),
  not changed here.

## 3. Design

### 3.1 A bundled app may declare agents

`capabilities.json` in a bundled release may also hold:

- `batten.model` aliases (CONTRACT-024), and
- `batten.agent` settings (CONTRACT-033): agents, their tools and states.

The bundled host binds aliases from the operator's profile layers, as it binds secrets and
connections today. It builds the Tether binding exactly as `LocalRuntime` does. It mounts
Tether's API at `/api/agent` (and at `/apps/<slug>/api/agent` on SD-013's host).
Admission refuses:

- a tool that names an operation the bundle doesn't declare;
- an alias with no binding;
- an agent store the operator didn't bind. A bundled app's agent store is a schema in the
  app's own store, as the stores binding names one on Databricks.

The instructions and any state prompt files are members of the release. The manifest pins
them by digest, like every other member.

### 3.2 Files a person attaches

An agent may declare an attachment resource:

```json
{"attachments": {"storage": "conversation-files", "media_types": ["image/png", "application/pdf", "text/csv"],
                 "max_bytes": 10485760, "per_turn": 5}}
```

- `storage` names a storage resource the app declares (CONTRACT-006). Objects go under
  `<session>/<id>`, written `create_only`.
- A person uploads through the host's file transfer (CONTRACT-012). The session's owner asks
  the agent API for an upload token for a session, a media type and an exact size. The token
  is bound to the person, the session and the object. Nobody else can attach to, or read from,
  someone else's session.
- The turn request names the uploaded ids. The binding turns each into Tether's
  `AttachmentRef`: id, media type, size and SHA-256, all checked against the object. The
  model gets the bytes in the form the alias's provider accepts (an image, a document or text).
  A type the provider can't take is refused before the turn starts.
- A tool may return attachments too (`ToolOutput.attachments`). They are written to the same
  resource and carry the same refs.
- Closing or deleting a session deletes its objects. SD-015's destroy deletes an app's.
- Audit records each attachment's id, type, size and digest. It never records its name or
  content.

### 3.3 What the studio stops needing

- **The Redis-backed realtime server.** A turn's events come from Tether's `/events`, behind
  the host's gate. Changes to the app the person is looking at reach the page through the
  host's realtime channels (CONTRACT-023).
- **Tools answered by the person's own page.** The App Expert changes an app today by driving
  the studio's page. On Batten, the page and the agent call the same declared operations, so
  "everything the agent does is something the person could do" still holds. Batten doesn't
  need tools answered by a browser.
- **Its own conversations store.** The studio keeps a session id, title and scope in its own
  records (CONTRACT-033 allows an app to keep session ids). Renaming and archiving are the
  studio's own operations.

## 4. Alternatives considered

- **Keep the App Expert outside Batten.** It would keep its own model calls, budget and
  realtime around Batten's gate, which is what moving the backend is meant to end.
- **Attachments as operation inputs.** Inputs are bounded and kept by the receipt, and file
  bytes don't belong there. File transfer already exists for this.
- **Tools answered by the page.** This would need a loop change in Tether, and Batten's
  operations already give the same guarantee.

## 5. Slices

1. A bundled app declares aliases and agents. The local bundled host binds them, keeps the
   agent store in the app's store, and mounts the API. Tests: CONTRACT-033's conformance cases
   on a bundled app; a tool that is an operation with a TypeScript hook; a refused undeclared
   tool.
2. Attachments: declaration, upload tokens per session, refs, model parts, deletion. Tests:
   another person's session can't be attached to or read; a digest mismatch is refused; an
   unsupported type is refused before the model is called.
3. The same on SD-013's host and, after SD-007 slice 3, on the Databricks host.

## 6. Depends on

- SD-010, built.
- CONTRACT-012's file transfer, built on the local host.
- SD-013 for slice 3's host of many apps.

## 7. Open questions

1. The App Expert ends a turn that has used its rounds with one last step that may not call a
   tool, so the person always gets a written summary. Should Tether offer that as a step
   policy, or should a Batten agent declare it?
2. The App Expert asks the person to choose between options, shown as buttons. Is a Tether
   approval enough for that, or does Tether need an "ask" stop reason with choices?
3. Should attachments count against the alias's token budget before the call, using the
   provider's own estimate?
