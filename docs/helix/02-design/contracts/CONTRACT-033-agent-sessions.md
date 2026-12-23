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
**Status**: Accepted. Built in `batten.agent` (the declaration) and `batten.tether` (the binding)
through SD-010 slice 5; decisions taken while building are under
[Decisions](#decisions).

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
  - MCP tools ([CONTRACT-039](CONTRACT-039-mcp-server.md));
  - skills and context-scope registries (an application uses Tether provider hooks directly until
    a state needs them);
  - a live-model evaluation; the runner replays fabricated cassettes (below);
  - multi-replica streaming.

## Normative Surface

### Agent workflow declaration

Interface `{id: batten.agent, version: '1'}`. Settings hold a list of agents:

| Key | Rule | Becomes |
| --- | --- | --- |
| `id` | `[a-z][a-z0-9-]{0,62}`, unique per application | `AgentSpec.id` |
| `version` | semver | `AgentSpec.version` |
| `title` | 1–80 characters | `AgentSpec.title` |
| `instructions` | text, at most 64 KiB | `AgentSpec.instructions` |
| `alias` | a declared `batten.model` alias (CONTRACT-024) | `AgentSpec.model` |
| `tools` | tool entries, each an operation plus description and schema (CONTRACT-032) | `AgentSpec.tools` (names) |
| `max_steps` | ≥ 1, at most the operator ceiling | `AgentSpec.max_steps` |
| `approval` | `auto` or `manual` | `manual` makes every effectful tool of the agent ask first |
| `roles` | roles allowed to start a session; empty means every admitted person | policy |
| `states` | ordered list (below); optional | the batten state provider |
| `evals` | a JSON Lines file of cases in the artifact; optional | the evaluation runner (`batten.tether.run_cases`) |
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
- A fact must finish within the binding's fact timeout (`AgentBindingConfig.fact_timeout_seconds`,
  default 2 seconds), itself inside Tether's hook timeout.
- A fact that raises, times out, or returns a non-boolean fails the step closed:
  `x.batten.provider_error` in Tether, `state_unavailable` in audit, with the fact's name and
  its cause (`fact_timeout`, `fact_error` or `fact_invalid`). Before a dispatch it
  refuses the call `x.batten.state_unavailable`.
- A fact reads only the held scope and read-only queries; it does not see the session's
  messages or tool results.

**Resolution.** The current state is the last declared state whose `when` facts all hold. Facts
are recomputed at the start of every model step and again before every tool dispatch.

**Transitions** are not declared separately; a transition happens when the facts change:
- a fact becoming true moves the session forward;
- a fact becoming false, for example because a record changed, moves it back to an earlier state.

This keeps every state reachable only through data the host and the application control. A change
of state between steps writes a `state_entered` audit frame with the state id.

**Enforcement.** A batten provider (Tether `BaseProvider`) implements three hooks:
- `prompt_section`: the current state's title and prompt (`Current stage: <title>`, then the
  prompt);
- `hidden_tools`: the agent's tools minus the current state's tools, so the model is not offered
  them;
- `before_call`: recomputes the state and refuses a call to a tool the state does not offer, with
  `Refusal("x.batten.state_tool_not_offered")` (Tether requires a provider's refusal codes to
  carry its namespace).

Tether removes hidden tools from the request (`tether/engine/providers.py`), and Tether 0.3.2
also rejects a model response that names a tool the request did not offer (the turn ends
`model_unavailable`, reason `invalid_response`), so a hidden tool never reaches dispatch. The
dispatch check is batten's, and it holds when the state changes between the step and the call,
for example because another person decided the request. An agent with no `states` gets none of
the state hooks. With states, a call rerun on resume is gated by the state at that time.

### Session scope

A session can be about named resources, for example one workspace. The host sets this **held
scope** when it creates the session, and nothing changes it afterwards.

```text
AgentRuntime.start_session(actor, agent, held, ref=None, title=None) -> session id
EmbeddedHost.start_session(request, agent, held, ref=None, title=None) -> session id
```

- `held` maps a resource kind (`[a-z][a-z0-9_]{0,62}`) to one or more ids. The application calls
  this from its own code, with ids it resolved from its data.
- No client can set it. Tether refuses `held` in the settings of a client's create or update
  (`managed_setting`). A session created through the HTTP API holds nothing.
- Before the session is made, the policy is asked `read_session` on `owner:<subject>` with `held`
  and no session id, so the application's hook can refuse it. It is asked again with the
  session's id before that id is returned.
- A `ref` that the person already used returns that session when it has the same agent and scope, and
  raises `session_ref_conflict` otherwise.
- The scope is in Tether's store, so every instance reads the same one. The session's owner can
  read it in the session's settings.
- The start writes an `agent:session:<agent>` audit frame, `session_started`, without the ids.

The standalone Databricks host runs no application code of its own, so it has no way to call this.

### Evaluation cases

The `evals` file holds one JSON object per line:

| Key | Meaning |
| --- | --- |
| `id`, `prompt` | required; ids are unique |
| `agent` | the agent; the first declared one by default |
| `held` | resource ids by kind. The session is started with them by `AgentRuntime.start_session` ([Session scope](#session-scope)), so the application's hook is asked about them before the fixture runs |
| `setup` | the name of an application fixture, run after the session is created and before the prompt is sent. A fixture with a required parameter is given the session id; one without is called with nothing |
| `model` | `replay` (the default) or `live` |
| `expect` | the checks below |

| Check | Passes when |
| --- | --- |
| `stop_reason` | the turn ended so; `final` by default |
| `offered` | these are the tools of the turn's first step |
| `called`, `not_called` | these tools were called, in order; none of these was |
| `refused` | a map from tool to code: the tool was called, and every call of it was refused with that code |
| `reply_contains` | a reply of the turn contains the text |
| `reply_not_contains` | a list: no reply of the turn contains any of these texts |

A refusal code is written as the model is given it: `x.batten.<reason>` or Tether's own reason
(`policy_denied`, `invalid_arguments`) for a call that never reached the host, and
`<status>: <code>` for one the host refused (CONTRACT-032). A tool that ran and failed, or whose
outcome is not known, was not refused. No check reads citations, because a reply carries none.

`run_cases` runs the replay cases
in order, each in a new session, on Tether's `replay_model` over a fabricated cassette, and skips
the live ones. A replay matches each recorded request exactly, so a change to the declaration,
a description, a state prompt or the fixture data fails the case until the cassette is
re-recorded.

### Store

- Tether's PostgreSQL store lives in a schema of its own (default `batten_agent`), with an owner
  and a runtime role, migrated by a provisioning identity, never at startup (ADR-021).
  `batten.tether.provision_agent_store(conninfo, runtime_role=...)` runs as the provisioning
  identity: it migrates Tether's schema and grants the runtime role the use of its tables,
  sequences and functions. `batten.tether.agent_store(conninfo)` runs as the runtime role and
  only opens and verifies the store. Both take `password`, asked for a credential on every new
  connection, and `lakebase_endpoint`, which a Lakebase database needs: Tether refuses a server
  whose durability settings it does not expect. A refusal is a `ValueError` with the store's
  code. A pooled connection is asked whether it is alive, one round trip, when it was last taken five
  seconds ago or more. One taken more recently is asked only when its socket shows that the server
  sent something or closed, so a connection that the server ended is replaced either way. One whose
  peer vanished without closing it shows nothing. If it is taken within the five seconds, the call
  that takes it fails with Tether's `CommitUnknown("database_commit_unknown")`, or for a read
  `StoreError("database_unavailable")`. When the network reports the peer as gone, that is at once;
  the connection is discarded and the next call opens another. When nothing answers at all, the call
  fails after Tether's `StorageLimits.io_seconds` (30 by default), and the connection keeps its place
  in the pool until the operating system gives it up; the next call uses another place. Asking first
  would not help there, because the question waits in the same way. Both need the wheel's `postgres` extra; the base install has
  the in-memory store and imports no PostgreSQL driver. Recovery runs as the runtime role.
- The local host keeps the store in its own cluster when the application names a schema
  (`LocalApplication.agent_schema`). `LocalRuntime.initialize` creates it, and
  `LocalRuntime.provision_agent_store` creates or upgrades it in a data directory that exists.
  `open` only opens it, as a login that owns nothing (`LocalRuntime.agent_store`).
- A host with more than one instance must use a store with fenced leases.
- Tether's in-memory store is for tests, and for a host that declares itself single-process and
  volatile. `AgentBindingConfig.storage` is the store (`tether.client.postgres.PostgresResources`
  `.storage`); None is the in-memory store.
- `AgentBindingConfig.client_limits.max_lookup_entries` is how many stored entries one turn may
  have for its result to be read: 2,000 unless the operator sets it, from 100 to 10,000. Any other
  value is refused by name when the binding is built. The default fits a turn that uses the default
  `max_steps` with one tool call in each step. With the in-memory store it is 1,000, which is all
  that store reads.
  - A turn that passes it is not stopped. Its changes are made and its entries are kept, but reading
    its result fails with Tether's `lookup_limit` (HTTP 500 `internal_error`). A host started
    with a higher limit reads the same turn.
  - The store must read as many. The Databricks hosts open it so, and the local host does with
    `LocalApplication.agent_client_limits`; another host gives
    `agent_store` the same `client_limits`. A store that reads fewer, such as the in-memory one
    above 1,000, is refused when the runtime opens.
- Tether requires `resume="off"` for a store it does not own, so recovery is explicit: after a
  restart the host calls `PostgresResources.recover_owner(actor)`, which marks the actor's
  expired turns `interrupted`, and a client resumes them (`POST /sessions/{id}/resume`).
  `mount_api(..., store=resources)` makes that call for each person at most every 30 seconds while
  they use the API. The Databricks host passes its store, and a local application passes
  `LocalRuntime.agent_store`.
- Application records hold no session state. They may keep a session id the application wants to
  list.

### HTTP

- The host mounts `tether_web_api.create_api(clients=..., authenticator=..., settings=...)` under
  `/apps/<slug>/api/agent` (`batten.tether.mount_api`, a `Mount("/api")` with Tether's
  `api_prefix="/agent"`, added last so it shadows no other `/api` route;
  `LocalRuntime.mount` adds it on the local host, with `drain=runtime.aclose` so that stopping
  the host ends its event streams and records a running turn as `cancelled`).
  `AgentRuntime.aclose` ends the turns, closes Tether, writes the frames that wait, and then
  raises one error that names everything that went wrong: turns that have not ended within the
  binding's limits, frames still being written, and audit records that were lost. Of those it
  gives Tether's counts: `undelivered`, `dropped_full`, `dropped_bytes` and `failed`. The last is
  the host's own capture refusing the record, at once or in the background (Audit, below). A
  record is written after the step it describes, so that refusal fails no call, and only the
  close reports it. In the first two cases the store or the log is still in use, and a later
  call waits again; a loss is raised again only when the counts have changed. A caller that
  closes the host after the agents does so in a `finally`. Tether may take
  `client_limits.shutdown_timeout_seconds`, and at least one second, for each audit write.
  That serves:
  - `GET` and `POST /sessions`;
  - `POST /sessions/{id}/turns`;
  - confirmations, resume, cancel and close;
  - `GET /events` (SSE).
- The batten `Authenticator.actor_for(request)` returns the actor the host's gate already
  resolved: the signed-in session, an exact `Origin` on non-GET requests, and `x-batten-actor`,
  which can only refuse (SD-009 section 2). A request the gate refused never reaches the API.
  `batten.tether.HostAuthenticator` answers 401 `unauthenticated` without a session, 409
  `actor_changed` when `x-batten-actor` names another subject, and 403 `denied` when its optional
  `admitted` says the host no longer admits the person, who did sign in.
- The Databricks host serves the same API at `/api/agent`, behind its request gate, when a release
  declares agents (`batten.hosting.databricks`). It refuses to start unless the operator binds
  them, every agent's alias is bound to a Tether backend with identity `caller`, and the stores binding names an agent
  schema. A turn acts with the token of the request that started it (CONTRACT-017, the hold). The
  host asks the store for the person's expired turns at most every 30 seconds while they use it.
  Its authenticator returns the actor the gate stored on the request, and first asks
  `still_admitted` (`HostAuthenticator(..., admitted=...)`), on every request and at each event and
  each heartbeat of a stream. A request it refuses before the answer has begun gets the gate's one
  uniform 403 (`{"status": "denied", "code": "denied"}`), and the reason goes only to the audit
  record (CONTRACT-001, admission by group, point 6). A stream that has begun ends at its next
  event, which is not delivered, or its next heartbeat, with no error frame.
- `ApiSettings.allowed_origins` is the host's own origin. The prefix and the limits come from
  operator settings.
- Tether's client enforces owner-only reads. A foreign session reads as not found.

### Policy composition

Tether's `Policy.authorize` is one batten function (`BattenPolicy`). The batten provider handles
what Tether's request cannot name. The first refusal wins:
1. a request without a host actor (`denied`). The ledger check is required: a host with no
   ledger passes explicit grants (`declared_grants`), and an agent provider without one refuses
   to start;
2. the host no longer admits the person (`Host.still_admitted`), asked at every Tether gate. A turn
   and a follower go on long after the request that started them. On the local host a person is
   admitted while the session they signed in with is open, so revoking them, signing out and the
   end of the session each end a running turn, and a stream that `AgentRuntime.client(actor).follow`
   reads, at the next gate. Tether is told `policy_denied`, and the audit frame
   `agent:refusal:unknown` says `person_not_admitted`. A batch actor is not asked about. An identity
   service that has no `still_admitted` (CONTRACT-001, `StandingIdentity`) is not asked here, only at
   each call;
3. the permission ledger:
   - `model/alias/<alias>` on every model call (policy);
   - `agent/session/<agent>` at every model step (provider);
   - `agent/tool/<agent>/<operation>` at every dispatch (provider);
4. the agent's `roles`, at every model step (provider);
5. the application's `authorize(AgentRequest) -> bool` hook, when supplied. The request names the
   session and its held scope each time. The session is missing only where the resource is the
   person's own list, `owner:<subject>`:
   - for every Tether gate;
   - before every dispatch, with action `dispatch`, the agent, the operation and the validated
     arguments, so a record-level rule reads the record as the actor (SD-010 section 4);
6. deny on anything that raises.

**Queries of the application's functions.** `AgentRequest` (`authorize`) and `AgentCall`
(`attributes`, under Audit) have the `query` method a fact has, on every request the runtime makes:
- It runs a declared operation that does not change data. Any other raises `query_not_read_only`
  and nothing is invoked.
- It runs through `Host.invoke` as the actor the function is asked about, never as the application, so
  the host's identity check and the row policies apply and the host records it like any call.
- It needs no web request and no token of the person. The host checks the actor each time, so a query
  made after the request ended works while the person is still admitted, and is refused after.
- A query that raised, was cancelled or did not end `succeeded` leaves no answer, even when the function
  ignored it: `authorize` is a denial (`policy_unavailable`) and `attributes` are omitted. A read that
  succeeds with no rows is an answer, and the function decides what it means.
- Its time counts in the function's own limit: Tether's `hook_timeout_seconds` for `authorize`
  during a turn and `read_timeout_seconds` outside one, and `fact_timeout_seconds` for `attributes`.
- The queries of `attributes` run one at a time, so describing frames takes at most one place of the
  host's `max_concurrency`. A query of `authorize` takes a place like any call; with none free it
  is refused and the request is denied.
- It ends with the function. A request that is kept and queried later raises `query_after_return`.

A policy that raises is a denial. Without an application hook, what the ledger and roles allow is
allowed. The host gate and the operation's own identity check still apply at `Host.invoke`.

Tether keeps only its fixed policy reasons, so a policy refusal reads `policy_denied` or
`policy_unavailable` there. A provider refusal keeps the batten reason as `x.batten.<reason>`. The
audit frame carries the batten reason either way.

When the application declares resource entitlements (CONTRACT-035), batten runs their check ahead
of the application's hook: the held scope at every gate, and at dispatch also the record the call
names. The gates of one turn, of one read of its result and of one follower's stream may reuse an
allowed answer about the held scope for less than one second, so a revoked row stops a running turn
at its first policy gate one second or more later. A dispatch always asks. Otherwise resource rules
belong to the application's hook and to its row policies.

### Audit

The binding writes `Observations` frames (operation names `agent:turn:<agent>`,
`agent:model_call:<agent>`, `agent:tool_call:<agent>`, `agent:approval:<agent>`,
`agent:authorization:<agent>`, `agent:state:<agent>`, `agent:refusal:<agent>` and
`model:stream:<alias>`, plus the host's own frames for each operation a tool invokes) for each:
- turn;
- model call;
- tool call;
- approval;
- state change;
- refusal.

Each frame carries:
- agent, session, turn, invocation, actor and state id;
- outcome, stop reason and token counts.

Frames never carry message, argument, result or reply text. A Tether record's frame keeps its
codes and ids (`source_turn_id`, `phase_turn_id`, `model_call_id`, `invocation_id`) and a model
call's token counts (`in=`, `out=`), so it correlates with the `model:stream:<alias>` frame of
the same `model_call_id`.

**A person who follows a session** has one row for each event they are given. Tether asks its read
gates two to four times for each event. All of them are asked, but an allowed one writes no row.
- *What is written.* An `agent:authorization:unknown` row, because Tether's read gates name no
  agent: one with `stream=opened` as Tether starts to read the feed, and one with `event=<name>` for
  each event, after its last gate and before it is handed over. The names are those of the HTTP
  route (`reply_text`, `entries_appended`, `session_updated`), for an in-process `follow` too.
- *The row is required.* Batten writes it itself, not through Tether's queue, which may drop a
  record. If it cannot be written, or takes longer than 5 seconds, the event is not delivered and
  the stream ends with an error: the route's last event is `stream_failed` with the reason
  `audit_unavailable`, and an in-process `follow` raises `ExecutionDenied("audit_unavailable")`.
  The turn goes on.
- *A refusal* in the stream is recorded as any other and ends it. Over HTTP that is Tether's
  ordinary end, with no `stream_failed`.
- *Streamed text.* Text that the model sends while the gate of the text before it runs is joined, up
  to 1,000 characters a piece, and handed over under one gate, which is asked after the text arrived
  and before anyone can see it. The order of the text and of the journal's entries is kept, no text
  waits for more to come, and a refusal delivers none of what waited. Each event sent still has its
  row; there are fewer events. Text is never split: one piece of more than 1,000 characters from the
  provider passes as it is, not joined.
- *Text that is dropped.* Up to 64 items of the model's stream are read ahead and wait, and the reader
  may hold one more. When the model call is closed before they are handed over, they are dropped:
  no gate is asked for them, and no event, row or journal entry shows them. A follower has the text
  delivered before. If the turn was cancelled or the model's time ran out, they also get `reply_reset`
  with the reason `cancelled` or `outage`, which says to discard that text. If a gate refused, they get
  no `reply_reset`, only the events of the turn's end. An error of the provider comes after the text
  before it, so it drops none.
- *A heartbeat* is checked and is not an event, so it has no row.
- *What is not recorded:* each separate check of one event, a check for an event that was never
  sent, and a heartbeat's checks.
- *Outside the stream* nothing changes. That includes the two checks of the HTTP request that asks
  for the stream of one session, so a request for another person's session still leaves its rows.

**One check for one read-back.** A read-back is one load of stored messages of one session, for
example when a model step loads the conversation. One recorded check may stand for all the messages
of one read-back (owner, 2026-12-17). Tether does so from 0.4.1
([tether #115](https://github.com/DocumentDrivenDX/tether/issues/115)), and batten writes one row for it:
- *What it says.* The row carries how many messages the check covers and the first and last position
  of them in the session's journal (`message_count=`, `first_position=`, `last_position=`). It never
  carries their text. It means that the person was
  allowed to read the session just before that load, not that each message was decided separately.
- *When it is allowed.* Only for `read_session`, for one person, one session and one load. The check
  is asked and committed to Tether's journal before any message is read. The next load asks again,
  and so does each request to the model after its last load.
- *Deny by default.* If the check is refused or fails, nothing is read. If one message is missing or
  does not match its digest, the whole read-back fails and none of its messages is used. A refusal
  has its own row, as now.
- *What it never covers.* A check of any other action, a dispatch, a piece of streamed text, or a
  follower's event. Each event sent to a follower keeps its own required row.
- *Who does it.* Tether asks the one check. Batten does not merge the rows of separate checks.

Every frame named above, except the host's own for an operation, the `session_started` frame and
the span of a model call also carry the attributes that the operator's function returns for it (`Attributes`). The
binding has no session field for an engagement or a case, so the application keeps that relation
and the function reads it.
- *What it gets.* An `AgentCall`: the actor, the session, and the agent, turn and declared
  operation where the frame has them. A check Tether makes outside a turn has no agent or turn, a
  refusal by the binding or a state change has no turn, and only a tool call or its refusal at
  dispatch has an operation. It never gets an argument, a message or a tool name the agent does
  not declare. The session of a refused request is the one asked for, which the actor may not own.
- *What it returns.* Up to 8 slots under the rules of CONTRACT-001. An entitlement refusal's frame
  also carries the binding's own `resource_kind`, `resource_action` and `resource_id`, which win over
  a slot of the same name.
- *When it is asked.* Once for each frame, and once for both frames of a model call, so tens of
  times in a turn and several at once. A frame with no session, such as the check before one is
  created, is written without asking. A follower's stream asks once for each row it writes, and the
  event waits for the answer, up to `fact_timeout_seconds`.
- *What it cannot do.* It describes a frame and never decides a call. If it fails, takes longer than
  `fact_timeout_seconds` or returns an invalid slot, the call goes on and the frame is written
  with `attributes` in `omitted`. A refusal or a state change is written inside Tether's provider
  hook, so there it also gets no more than is left of the first four fifths of
  `hook_timeout_seconds`, which the state's facts share. Frames of Tether's own records, and of a
  gate the entitlement check refuses, are written in the background, in order, and a turn does not
  wait for them. When more than 256 wait, the open lookups are given up and those frames list
  `attributes` in `omitted`. `AgentRuntime.aclose` writes the frames that wait; a host that dies
  loses them.

## Error Semantics

| Condition | Where | Code |
| --- | --- | --- |
| Invalid declaration or state table | admission | `invalid_declaration` |
| Unregistered fact | admission | `unknown_fact` |
| Agent not approved in the ledger, or the actor lacks a role | model step | `permission_unbound` or `role_denied` in audit; Tether `x.batten.provider_error` |
| Tool not approved in the ledger | dispatch | `x.batten.permission_unbound` |
| Tool not offered by the current state | dispatch | `x.batten.state_tool_not_offered` |
| The entitlement check or the application hook refuses a dispatch, or fails | dispatch | `x.batten.denied`, `x.batten.policy_unavailable` |
| Fact failed | step or dispatch | `state_unavailable` in audit; `x.batten.state_unavailable` at dispatch |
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
   - a scripted call to `decide` is refused, and no invoke happens (Tether rejects the response
     as `invalid_response`; a state that changes before the dispatch refuses the call
     `x.batten.state_tool_not_offered`);
   - after another person submits a request, the next step offers `decide` and the prompt section
     changes;
   - after the decision, the session returns to the first state;
   - every state change is audited.
6. A failing fact ends the step with `state_unavailable` and offers no tool.
7. A turn killed mid-step is recovered as `interrupted` (native PostgreSQL).
8. Audit frames contain no message, argument or result text.
9. A follower has exactly one row for each event delivered, over HTTP and in process. An event whose
   row is not written is not delivered.
10. A person who is revoked or signs out loses a running turn and an open stream, over HTTP and in
    process, at the next gate. Another person's go on.

Where they run: `tests/agent/test_agent_sessions.py` (1 to 6 and 8, unit, in-memory store),
`tests/agent/test_follower_records.py` (9, the same store),
`tests/agent/test_still_admitted.py` and `tests/local/test_local_revoked_streams.py` (10),
`tests/agent/test_read_ahead.py` (9 for text that is joined, and for its refusal and its loss),
`tests/agent/test_store_checks.py` (the pool's check and a peer that vanished, native PostgreSQL),
`tests/agent/test_agent_restart_native.py` (7, a killed child process, with CONTRACT-032
conformance 4: the resumed call sends the same key and the row changes once),
`tests/local/test_local_agent_store.py` (7 over HTTP, with the local host's own store and a
killed host process) and
`tests/agent/test_agent_api_native.py` (the HTTP surface on the real desk: a turn, the `/events`
replay, another person's session not found, an actor change and an unauthenticated request
refused) and `tests/apps/assistant.spec.ts` (the desk's assistant page in a browser: an answer
appears, a reload reads the conversation back, an actor change and another person's session are
refused).

## Who needs it

- An approval-desk assistant that offers `decide` only while a request awaits the signed-in
  reviewer.
- Any assistant whose next safe action depends on what has already happened in the record or the
  session.

## Decisions

Taken while building slices 3 and 4; each is the smallest option that meets the conformance
cases.

1. **A turn is a mounted Tether route (former open question 1).** CONTRACT-001 gains no
   long-running operation kind. Tether owns the turn, and its route is the HTTP surface.
2. **A fact sees the held scope and read-only queries only (former open question 2).** It does
   not see committed tool results, so a state cannot be reached through what a model said.
3. **The turn's actor for facts and roles.** Tether's provider hooks receive the session, not
   the actor. The policy remembers the host credential of the turn's actor when Tether asks it
   `read_session` for the session, which it does when a turn starts or resumes and before each
   step. It keys them by session and subject, because Tether asks the policy before its own owner
   check, and a hook reads only the session owner's entry; a hook with none fails closed.
4. **Session start is checked at each model step.** Tether's `create` names no agent, so the
   agent grant and the roles are checked when the agent first runs, and at every step after.
5. **`manual` approval through the tools.** Tether's session approval mode is set by the
   client, so it can only add questions. An agent declared `manual` makes each of its effectful
   tools ask first; two agents that share a tool name must agree on it.
6. **No tracer binding.** `Observations` has no span interface; Tether's trace context still
   reaches the model provider (CONTRACT-024 amendment).

## Open Questions

None.