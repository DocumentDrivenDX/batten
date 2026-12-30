---
ddx:
  id: CONTRACT-001
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-004
      kind: informed_by
---

# Public host API contract

**Contract ID**: CONTRACT-001
**Type**: library boundary
**Version**: proposed v1

## Purpose

Define the proposed public lifecycle/configuration/service boundary used by
development and deployed embedders. This contract replaces private host-helper
coupling; it is independent of any reference application's API or implementation.

## Scope and Boundaries

- In scope: factory, lifecycle, service registration, resource ownership,
  component readiness, invocation, safe outcomes, and compatibility.
- Out of scope: exact platform-specific data schemas, ontology semantics,
  wire transport, HTTP routes, and organization approval policy.
- Owner: Batten; Erik LaBianca owns review of this proposal.

## Normative Surface

All public I/O MUST be asynchronous. Factories and immutable declarations MAY
be synchronous. The module paths and signatures below are proposal contracts,
not claims of delivered APIs.

| Element | Type / Shape | Required | Rules |
|---------|---------------|----------|-------|
| `batten.runtime.create_host(config, services)` | `(HostConfig, HostServices) -> Host` | yes | Pure factory; no I/O, environment read, concrete adapter import, or mutable global registration. |
| `Host.start()` | `async -> None` | yes | Starts owned resources and prepares required components; succeeds only when required capabilities are ready. Calling while running is idempotent. |
| `Host.aclose()` | `async -> ShutdownReport` | yes | Seals admission, revokes active capabilities, drains/cancels work under configured deadlines, closes owned resources in reverse dependency order. Repeated close is safe. |
| `Host` context manager | `async with -> Host` | yes | Entry awaits start; exit awaits close. A failed start runs owned-resource cleanup and cannot report ready. |
| `Host.admit(artifact)` | `async (ArtifactRef) -> AdmissionOutcome` | yes | Obtains verified metadata through the artifact service; checks SDK/capabilities/policy before execution and prepares required modules. |
| `Host.invoke(call)` | `async (OperationCall) -> OperationOutcome` | yes | Dispatches only an admitted declared operation under verified actor/capability, current permissions and required confirmation. |
| `Host.readiness()` | `async -> ReadinessReport` | yes | Reports host state and per-component safe outcomes; readiness is observation, not a platform support assertion. |
| `HostConfig` | Frozen typed value | yes | Contains limits, ordered component selections, artifact/admission policy references, and resolved application settings. No raw credential values. |
| `HostServices` | Frozen named protocol bindings | yes | Identity, artifact admission, execution, durable work, audit, diagnostics, and component registry. No introspection of a consuming host's objects. |
| `ServiceBinding` | `{service, ownership}` | yes | Ownership is `borrowed` or `owned`. A borrowed service MUST NOT be closed or have its global configuration changed by Batten. |
| `ComponentRegistry` | Host-registered providers keyed by capability and interface version | yes | Registration is explicit at composition; plugin metadata cannot install a provider. Duplicate/ambiguous providers refuse construction. |
| `ComponentDeclaration` | `{kind, version, required, payload}` | yes | Module-owned, versioned payload preserved losslessly. Core neither interprets ontology/data meaning nor discards unknown extension content. |
| `CapabilityProvider` | Public generic prepare/invoke/retire interface | per selected component | Declares provided/required capability IDs; validates its own payload; reports readiness and generic dependency references. Concrete native clients stay private. |
| `OperationCall` | Declared operation identity, validated input reference/value, verified actor reference, capability, confirmation reference | yes | No raw connection, host object, credential, or driver exception crosses the application boundary. Input/output validation uses the owning declared schema validator. |
| `ShutdownReport` | `{state, retained_resources, outcomes}` | yes | State is `closed` only when owned cleanup has completed. Otherwise `draining` names safe resource IDs and the cleanup outcome. A timeout never claims completed shutdown. |

In the code today, `Host.admit` returns a boolean and `Host.readiness()` returns the host
lifecycle string; the richer `AdmissionOutcome` and `ReadinessReport` types remain proposed.

Host lifecycle states are `new`, `starting`, `running`, `draining`, and `closed`.
Invocation is admitted only in `running`. A closed host is not restarted; create
a new instance. Shutdown deadlines come from resolved typed configuration, not
hardcoded invented values.

The provider interface is:

- `prepare(declaration, context)` is asynchronous and returns a component handle,
  provided capability IDs/versions, dependency references, and readiness outcome.
- `invoke(handle, call)` is asynchronous and returns the module-defined outcome.
- `permanent_id(actor)` of an identity service is optional (`PersonIdentity`). It returns the
  caller's permanent person id (SD-035 3.10, SD-042), or `None` for a batch or service actor or when
  the host can name no id. It is the string a person's entitlement rows name and, on a shared
  installation, the string the host signs; it is set on installations with a database role per person
  too, where nothing is signed and owner columns hold native role names. The runtime
  sets `OperationCall.person_id` from it for every call, replacing any value passed in; an execution
  or a hook reads it there. The signer of table work calls the same method.
- The factory of an application's `execution` (`LocalApplication.execution`,
  `DatabricksBindings.execution`) takes `(tables, people)`. `people` maps each native role to an
  `InstalledPerson` (`id`, `login`) on an installation with a database role per person, and is empty
  on a shared one. The Databricks host reads it once, when it starts; the local host fills it when it
  opens, so code reads it when a call runs, not when it builds. A person added later enters it only at
  the next start. `LocalRuntime.person_id(login)` returns a fixture login's minted `local:<32 hex>` id
  after `open`, on either profile.
- `still_admitted(actor)` of an identity service is optional (`StandingIdentity`). It says whether the
  service still admits the person at all. Work that outlives a request asks it through
  `Host.still_admitted` (CONTRACT-033). It never grants an operation; `check` does.
- `retire(handle, context)` is asynchronous and returns retired or a safe dependency/
  authority refusal; it does not imply deletion of durable data.
- Required capabilities and component dependencies form an acyclic graph. Core
  orders preparation and retirement; the provider supplies domain-dependent
  references and validates native compatibility. Capability IDs are opaque to core.

An ontology module MAY supply ontology-specific typed clients, schema declarations,
and operations from its own public package. Core MUST NOT define `OntologyType`,
`OntologyPort`, a query language, an ontology schema version, or a special
ontology load-order branch. Schema validation and relationship dependency checks
are the module's responsibility; generic readiness/dependency ordering is core's.

Development composition MUST use this same host interface and public platform
factories. Its own `run_project`, `stop_project`, and `project_status` interfaces
supervise the project process and owned PostgreSQL 18 instance. Fabricated identity
is explicit, loopback-only, and not accepted as deployed identity evidence.

### Shared application execution

PRD FR-43/44 require shared services without merged authority. `Host.admit` MUST
check required application evidence under CONTRACT-002. `Host.invoke` MUST bind
application/actor identity, declared capability and authorized target, rechecking
current access for cross-application graph calls. A graph relationship MUST NOT
confer a grant. CONTRACT-009 governs module-owned discovery and service bindings.
The host MUST verify binding evidence, exact consumer/export/deployment revisions
and current authority on use. Discovery does not admit code or provision resources.
Interactions MUST use reviewed public provider interfaces, including qualified
owner-published table access; no private object or raw shared database connection
crosses the application boundary.

Resolved limits MUST bound each application's and owner's concurrency and resource
use; configured scheduling MUST preserve fairness. Revocation and application
shutdown MUST preserve other applications' borrowed services and allocations.
Host-owned diagnostics MUST attribute admission, invocation, refusal and capture
loss to safe application/artifact/cohort identities. Required telemetry MUST NOT
be disabled by application settings. Exact telemetry failure policy, resource
accounting and graph-operation surfaces require contracts before source work.
The command/query and attribution obligations below apply to every selected provider.
These requirements do not promise hostile-code isolation or measured fleet capacity.

OpenTelemetry (OTel) is the required instrumentation model. Its baggage carries
propagated correlation metadata; it is not an authentication channel.

### Default command/query execution

- The exposed operation model MUST default to Command Query Responsibility
  Segregation (CQRS). Declarations MUST distinguish commands from queries;
  adapters MUST preserve that intent across routes, tools, UI, events and hooks.
- Queries MUST NOT mutate business state or publish business effects. Necessary
  telemetry, access audit and bounded cache bookkeeping do not turn a read into
  a business command. A provider unable to enforce a required query boundary
  MUST refuse it before effects rather than silently allow a write.
- Commands MUST pass the same declared input, capability, current authorization
  and confirmation gates on every surface. Database writes, message publication,
  storage mutations and agent-triggered effects cannot bypass this path through
  a local hook or raw native client. Existing exceptional SQL and maintenance
  paths MUST remain explicitly authorized, attributed and audited.
- Command identity MUST remain stable across retries of the same logical command;
  attempts MUST remain distinguishable. Reuse with changed intent, payload or
  authority MUST refuse. Provider-qualified deduplication and reconciliation
  govern recovery; CQRS promises neither exactly-once delivery nor a transaction
  across resources. Unknown outcomes MUST NOT be retried as fresh commands.
- Queries MAY return a projection with declared freshness/consistency limits;
  command success MUST NOT imply immediate visibility in a separate projection.
  Batten MUST preserve upstream UMF action, receipt and transaction semantics.

### Trusted attribution and causal continuity

- The host MUST establish attribution from authenticated identity or explicit
  authorized non-user authority. Caller input, message headers and OTel baggage
  MUST NOT establish a principal, grant, role or delegation.
- Invocation context MUST retain the initiating user when present, effective
  execution principal, authorized delegation, application/artifact/cohort,
  operation and resource identity, logical run/command and distinct attempt
  identity. Approval authority MUST remain distinguishable from the requester
  and executor. Autonomous work MUST name its service/application authority;
  it MUST NOT invent a user or impersonate the approving human.
- Background jobs, schedules, messaging delivery/redelivery, worker placement,
  agent/tool calls and cross-application calls MUST preserve causal origin.
  Execution MUST recheck current grants and bounded delegation, including after
  revocation; retaining the original user identity confers no continuing right.
- Propagation across process or durable-message boundaries MUST be integrity
  protected by the selected trusted transport/store and scoped to its audience.
  Imported remote context MUST be treated as untrusted correlation until verified.
  Concurrent requests, reused workers and pooled database sessions MUST NOT leak
  actor, delegation or trace context between calls; cleanup MUST survive failure
  and cancellation. No user credentials are persisted with causal context.

### System instrumentation and durable audit

- Every database, messaging, AI gateway, storage, search, secret-resolution,
  worker, graph and other system interaction MUST have host/provider-owned
  OTel instrumentation, including reads, refusals and failures.
  Applications MUST NOT disable required capture or bypass instrumented ports.
  This includes supporting lifecycle/control interactions under explicit host
  authority, even where no business command or human initiator exists.
- Instrumentation MUST correlate traces and logs with trusted application,
  operation, run/attempt and permitted user/effective-principal references.
  Metrics MUST use bounded dimensions; per-user identity MUST NOT become an
  unbounded metric label. Existing native instrumentation SHOULD be reused
  without duplicate capture; missing coverage MUST be supplied at the adapter.
- Providers MUST apply the strongest supported native user/delegated attribution
  consistent with current grants. Batten correlation and native enforcement MUST
  be reported separately. A service-principal call MUST retain its actual native
  principal and initiating-user correlation; a tag MUST NOT claim user execution.
  A required unavailable native identity capability MUST refuse before effects.
  Otherwise the exact native-attribution gap MUST remain observable.
- Messaging MUST correlate publish, delivery, retry and consumer outcomes.
  AI interactions MUST correlate agent/tool/model invocations, native request
  references and available usage/cost accounting without logging prompts,
  completions or private payloads by default. Unsupported accounting stays unknown.
- Durable audit MUST retain authorization/approval decisions and attempted,
  completed, refused, failed, cancelled or uncertain effects, plus attributable
  reads/access. It MUST be protected against application alteration/deletion and
  queried/exported only under current scope and access policy. Audit retention,
  integrity protection and operator access MUST be explicitly contracted.
- Trace sampling MUST NOT sample away required audit. Trace context MAY be absent;
  logical operation/run/attempt identity MUST still support reconstruction.
  Capture loss, overflow, exporter outage and audit-write failure MUST be visible.
  A required audit precondition failing before an effect MUST block admission to
  that effect. Failure after a possible effect MUST preserve uncertainty and
  reconciliation, never claim rollback or successful audit persistence.
- The host MUST define bounded buffering/backpressure and loss policy before
  execution, separating diagnostic-export failure from required audit capture.
  Neither application settings nor an outage may silently downgrade required
  evidence. Cross-service atomic audit/effect persistence requires exact provider
  evidence; it MUST NOT be inferred from a local database transaction.
- Capture MUST minimize identity disclosure and redact before export. Credentials,
  raw SQL parameters, message bodies, prompts and inaccessible resource names
  MUST NOT enter telemetry by default. External propagation MUST allowlist safe
  correlation; user identity MUST NOT be placed in unrestricted baggage.

OTel conceptual grounding: [context propagation](https://opentelemetry.io/docs/concepts/context-propagation/)
and [sensitive-data handling](https://opentelemetry.io/docs/security/handling-sensitive-data/).
These are unversioned upstream guidance. Exact OTel API/SDK, semantic-convention
and integration versions, local event mappings, capture/query schemas, bounds,
ordering/continuation and recovery remain required focused contracts before
source implementation, except for what the next section selects.

### Audit frames and export (built)

The `Observations` port is unchanged: `scope` opens a call's span and `capture` writes a
frame. What the host knows beyond those arguments travels in a context variable
(`batten.contracts.audit_facts`) that a provider may read and may ignore.

- *Attribute slots.* `Operation.attributes` lists at most 8 `(slot, input field)` pairs. A
  slot is `[a-z][a-z0-9_]{0,31}`. The host copies each declared field onto every frame and
  the span of the call, a refused call included. A value must be a boolean, a 64-bit
  integer, or 1 to 128 printable characters; any other value is left out and its slot is
  named in `omitted`. Values are the caller's inputs, not verified facts, and the
  application declares only fields that are safe to keep in an audit log.
- *Slots in a packaged release.* `capabilities.json` may hold `audit`, which maps an action to
  its slots: `{"audit": {"save": {"engagement": "engagement_id"}}}`. The manifest pins it like
  any other member, and every host that serves the release applies it, jobs included. Slots need
  no binding and no permission. An invalid slot or an undeclared action refuses the release.
- *Attributes of an agent's frames.* An agent's turns, model calls, tool calls, approvals,
  state changes and refusals have no inputs the host may copy, so it asks a function the operator
  supplies (`Attributes`, CONTRACT-033), under the same slot rules. A request that names no
  session, such as creating one, is not described. The frames of the operation a tool invokes
  are the host's own and carry that operation's slots.
- *Signed subject.* On a table installation of UMF's shared person role (SD-035), the host
  adds the attribute `subject` to the frames of each table call: the permanent id it signed the
  call for (`workspace-user:<id>`, `invited:<32 hex>` or, on the local host only,
  `local:<32 hex>`, or `application` for batch work). The
  frame's `actor` is unchanged. A per-person installation adds no such attribute. A declared
  slot named `subject` is replaced by it.
- *Frame fields.* An audit frame carries `at_ns`, and `code`, `attributes`, `omitted`,
  `trace_id`, `span_id`, `via` and `client` when known. `via` names the surface a call came
  through (`mcp`, `tether`) and `client` the name an MCP client declared; both are facts the
  surface sets with `batten.contracts.surfaced`, and `client` is never identity (CONTRACT-039). A refused call has its `code` and a span. The
  `started` frame is written before the span opens, so it has no `span_id`; `invocation`
  joins it to the rest.
- *Incoming trace.* One valid version 00 W3C `traceparent` header on an admitted request
  makes the caller's span the remote parent. It is correlation only: it sets no identity and
  does not change sampling, which stays on. Its span is marked `parent_remote`. Any other
  value starts a local trace. `tracestate` and baggage are not read.
- *Outgoing trace.* A request to a declared connection (CONTRACT-029) or to a model provider
  (CONTRACT-024) carries a version 00 `traceparent` with the trace id and the id of the span it
  was made in: the operation's, or the model call's own in an agent's turn. The sampled flag is
  set. A request made outside a call, or under a provider that opens no span, carries none. An
  application that sets the header on a connection keeps its own value. The header holds ids
  only: no identity, attribute, `tracestate` or baggage leaves the host.
- *Capability calls.* Every capability call is recorded twice: `started` before its provider
  is called, then how it ended (`batten.contracts.recorded`; storage and egress follow the
  same rule). A secret is recorded once, before its value is given out. If `started` cannot be
  recorded, the provider is not called and the refusal is `audit_unavailable`. If the ending
  cannot be recorded, the caller gets no result: a change is `uncertain`, anything else
  `audit_unavailable`. Contracts with a closed code list use their own: messaging
  `unavailable` with effect `none` or `unknown`, storage the same, and service binding
  `store_unavailable`. An agent's model call streams its text as it comes and holds the complete
  response until the ending is recorded. A refused call stays refused whether or not that is recorded. A
  `started` frame with no ending means the host stopped, or lost its record, during the call.
- *The durable record.* On Databricks an App's disk does not outlive it. When the stores
  binding lists `audit`, each audit frame is first committed to `audit_events` in the stores
  schema. The runtime role may insert and read rows; triggers refuse an update, a delete and a
  truncate to every role. A frame the table does not take is not captured, so the rules above
  apply to it. Spans are not kept there. Nothing removes old rows.
- *Ingress denials.* The Databricks gate and the local host record refusals as
  `identity:refused`. The local host records a request with no session, a request sent for
  another person, and an unknown login; the gate records a forwarded identity it does not accept. Each reason
  is limited to 10 frames a minute for the host, across all its routes; the tenth says `limit_reached`, and the next frame after
  the minute says how many were `suppressed`.
- *Export.* Only the operator's environment turns on export
  (`BATTEN_OTLP_ENDPOINT`, `BATTEN_OTLP_HEADERS`, `BATTEN_OTLP_PROTOCOL`); an invalid value
  refuses the start. The host sends OTLP/HTTP in its JSON encoding, or OTLP/gRPC when the
  protocol is `grpc`: audit frames as log records and spans as spans. It sends only frames already written to the local log, so the local redaction
  applies to both. The endpoint is HTTPS, or HTTP on loopback, and redirects are refused.
- *Loss policy.* The local log is the required capture. Export is best effort and never
  changes an outcome. Each signal has a queue of 2048 frames. Statuses 429, 502, 503 and 504,
  the gRPC codes OTLP calls retryable and network failures are retried with the same frames, so a collector may see a frame
  twice; any other failure drops the batch. The local log records when export starts
  failing, when it resumes and how many frames were lost. A batch still being sent when the
  host stops is stated as `in_flight`; if the send ends before the process does, one more
  line says how.

Not built: `traceparent` on calls other than connections and model providers (SQL, storage,
messages), metrics, and the protobuf encoding over HTTP.

### Replacements for development-host coupling

| Responsibility | Public owner |
|----------------|--------------|
| Host application construction and registry wiring | `create_host`; `batten.asgi.create_app(host, identity)` |
| Worker defaults and child configuration | `batten.workers.WorkerPolicy` supplied through `HostConfig` |
| Permission/settings interpretation | Core declaration/policy types and composition's typed configuration resolver |
| Embedded database opening and shutdown | Owned `batten.postgres` service plus host-dev's PostgreSQL 18 helper session |
| Signal, logging and diagnostic setup | `batten.dev` supervisor and injected diagnostic sink; host async lifecycle |
| Source lookup/import-path mutation | Installed public packages; no checkout-discovery replacement |

### Capability interfaces

Two host-facing ports are named, versioned capability interfaces that an application
may require and a host binds to a provider (see CONTRACT-003 and CONTRACT-004). The
service inventory in `docs/services.json` records their providers.

| Interface | Port | Promise |
|-----------|------|---------|
| `batten.data.relational/1` | `batten.tables.TablePort` via `TableExecution`, or scoped `batten.contracts.Execution` with the selected-execution interfaces for structured reads | Operations on an application's own records run for the calling `Actor`, and a mutation outcome is recoverable from its original invocation |
| `batten.identity/1` | `batten.contracts.Identity`: `check(actor, operation)` | Each operation is allowed or refused for the calling `Actor` before it runs. An application that declares `operations: ["read"]` may also ask, from a job, whether a person is still admitted: `context.person(subject)` (CONTRACT-021 rule 5) |

For prepared D1 operations, the host scope pins the portable application's source
digest. The operator pins the read artifact separately and admits its write
companion against that artifact's digest and schema head. The provider accepts a
verified person scope and binds the owner from that scope. Ordinary commands and
selected reads use the same host admission, dispatch, and observation interfaces.
Schema setup and migration run through the deployment-owned binding.

**Person-only operations (built in portable `batten`; no shipped host wires them; CONTRACT-037).**
After `Identity.check` allows a call to an operation declared `person_only`, in every phase, the
gate also needs a passkey assertion made for that call: an undelegated person, no cursor or
confirmation, and a verifier (`HostServices.presence`) that admits `OperationCall.presence` for the
application, subject, session, operation and inputs. Otherwise the call is refused (`person_only`,
`presence_unbound`, `presence_required`, `presence_invalid`) before any entitlement read.

**Identity, proposed additions.** Version 1 may gain, without a major change, optional
`Actor` claims for organisation groups and a provider that reads the identity a managed host
forwards in request headers, so that Databricks Apps and the studio share one carrier.
Operations stay allowed or refused through `Identity.check`; a claim never grants access by
itself.

**Group claims on Databricks (built; `batten.hosting.databricks.identity`).** The claim is
not carried on `Actor`: the Databricks provider keeps each verified person's groups beside its
verification cache and `check` resolves roles from them, so no caller can supply one.

- *Source.* The person's own forwarded access token, sent to the workspace's SCIM `Me`
  endpoint (`WorkspaceMe`); the same answer that verifies the token lists the person's
  `groups`. Databricks documents that list as including inherited groups (`indirect`), so
  nested membership would be the workspace's to resolve; that is from its documentation, not
  observed (the dev workspace returned only `direct` entries). No
  service principal and no listing of groups is needed; the App's principal needs no group
  permission. Groups are read only in `token` verification; `headers` mode has no
  verified source, so configuring group roles without a verifier is refused at start.
  A header such as `X-Forwarded-Groups` is never read.
- *Grant.* The approved environment's optional `groupRoles` lists `{group, roles}`, where
  `group` is the workspace group's SCIM id (stable under rename) and `roles` are roles the
  application declares. Members gain those roles in addition to their roster roles, so
  per-operation checks are the existing `roles` authorizations. Without `admit` (below) a group
  admits nobody: a person must still be an explicitly listed, bound user with a role.
- *Freshness.* Groups are re-read with the verification, every `verification_ttl` (60 s) per
  person; a grant is used only while its read is younger than that. A call or a turn that
  outlives its read makes it again, while it still holds the person's token. A person removed from a
  group therefore loses the group's roles within 60 s of the workspace reporting the removal
  (any propagation delay inside the workspace is not measured), and sooner if their token
  stops verifying. The cache is keyed by token hash and a grant is stored only after the token
  is shown to belong to that person.
- *Failure.* A `Me` read that fails, times out, exceeds 64 KiB or carries a malformed
  `groups` list, or says the person is not active, fails the verification (the 64 KiB cap, total read deadline and strict
  parse apply to every `token`-mode deployment, not only those with `groupRoles`): the request is refused (`unverified`) and the
  person's group grant is dropped. A group id nobody maps grants nothing.
- *Groups for the app engine (built; SD-022 slice 1).* With `groupNames` in the approved
  environment, the person given to the app engine carries `attributes.groups`: the SCIM id of
  every group `Me` named, plus the `name` of each listed group (`[{group, name}]`) or, with
  `"workspace"`, every display name that is printable, at most 256 bytes and not all digits,
  sorted and without duplicates. A `name` matches `[a-z][a-z0-9_-]{0,63}`; ids and names are
  each unique, and a malformed value or one without `token` verification refuses the start. A
  person whose groups could not be read is refused, and more than 1,000 groups is a failed read.
  A batch actor gets `[]`. The receipt identity appends the same list, so a retry with the same
  key after any change of the list is `invocation_conflict`. Without `groupNames` the identity
  input and the receipt are unchanged. The local host refuses a fixture actor whose `groups` and
  `attributes.groups` differ. `groupNames` applies only to a prepared application: a deployment
  that serves UMF tables has no app engine, and its tables never read the list, so it has no effect
  on what they decide.
- *Not built:* claims on `Actor`
  for other hosts, the local host and studio, Entra or account-level groups beyond what
  `Me` returns, per-group audit frames and an administrator view of effective roles.

**Admission by group on Databricks (built; [SD-022](../solution-designs/SD-022-a-persons-groups-on-the-databricks-host.md) slice 2).** An entry of `groupRoles` may also say
`"admit": true`. A person who is not on the roster is then admitted while the workspace's `Me`,
asked with their own token, says they are in that group.

1. Nothing is admitted by omission: without `admit` on an entry of the approved environment, a
   person off the roster is refused as before, and `Me` is not asked. The roster may be empty only
   where a group admits.
2. The roster wins. A login or a workspace user id on it is never admitted by a group instead.
   `Me` vouches for the user id and the email, not for the workspace part of the forwarded
   `<user id>@<workspace id>`: where the roster has people, that part must be one of theirs, and
   otherwise it is the proxy's, as the email header is.
3. The person gets the roles their groups grant, subject `user:<email>`, and the key
   `workspace-user:<workspace user id>`, which no roster entry may hold for somebody else.
4. **The login is pinned** to the workspace user id in the stores schema (component `identity`), in
   one statement that every instance shares. Another user id with that login is refused until an
   operator releases the pin (`batten-databricks person-release`) or puts the new person on the
   roster. The roster's own people are pinned at each start. The App's login cannot delete a pin.
5. **One admission is one read of `Me`,** for 60 seconds. `check` reads again after that with the
   token the request still holds; without a token or an answer the person is refused.
6. Each admission writes the required row `identity:admitted`, with the person as the actor and
   the ids of the admitting groups. If it cannot be written, they are refused. A refusal is the
   one uniform `403`; its reason (`no_admitting_group`, `not_added`, `mismatch`, `pin_unavailable`,
   `audit_unavailable`, `unverified`, `malformed`) goes to the audit record only.
6a. On a UMF table installation of the shared person role (SD-035), the first admission of each
   person, by any door, writes the row `people_seen` (component `identity`) and the required audit
   row `identity:first_admission` in one transaction. The row's attributes are the person's
   permanent id (`subject`: `workspace-user:<workspace user id>` or `invited:<32 hex>`; on the local
   host also `local:<32 hex>`) and the door
   (`path`: `roster`, `group` or `invitation`). If it cannot be written, the call is refused with the
   uniform `403` (`audit_unavailable`); a person with no permanent id is refused as
   `no_permanent_id`. A repeat call writes nothing.
6b. A deployment serves such an installation only when its hosted PostgreSQL binding says
   `"identity": "shared"`, its stores binding lists `audit` and `identity`, and the host is given its
   key in `BATTEN_IDENTITY_KEY`. The field without the key, or the key without the field, refuses the
   start. There a group admits anybody in it (point 9 does not apply), invitations are allowed with UMF
   tables, and each table call is signed for the admitted person with their effective roles.
7. The start is refused without `token` verification, without `audit` and `identity` in the stores
   binding (so the row of 6 outlives the App's own disk), and with `"admit"` other than `true`.
8. **What outlives a request asks again** (SD-022 slice 3). An agent's turn asks
   `still_admitted` at every gate (CONTRACT-033), and a session stream over HTTP at each event and
   each 15-second heartbeat, so a quiet stream ends too. Each reads `Me` again when the last read
   is older than 60 seconds, with the token the turn or the request still holds. A person who has
   left the group, or whose token has gone, is refused, and the turn or the stream ends. A request
   to the agent API refused this way after the gate let it in gets the same uniform `403` as
   point 6, with the reason in the audit record only.
9. Where the deployment serves UMF tables, a group admits only a person the operator has added with
   `tables-migrate --add-person`, under the workspace user id the person signs in with. Anybody else
   in an admitting group is refused with the uniform `403`: `not_added` when the login was not added,
   `mismatch` when it was added with another user id. The host learns of a person added after its
   start when it starts again. Nobody is created from group membership. On any path, a host does not
   start when the roster gives a login the operator added another workspace user id.
10. **A realtime channel asks again** (SD-022 slice 4). The route asks `still_admitted` when the
   stream opens and at each recheck (CONTRACT-023), before the audience and the ledger, also for
   a broker the operator supplies. It reads `Me` again when the last read is older than 60
   seconds, with the token the request still holds. A person who has left the group, or whose
   token has gone, gets the uniform `403` of point 6 at the open, and an open stream ends as
   `revoked`. The audience `everyone` of the broker the host builds counts the roster and the
   people a group admitted.

**Admission by invitation on Databricks ([SD-034](../solution-designs/SD-034-people-admitted-by-invitation.md) slice 5a).** Where the release declares
`invitations` (CONTRACT-035) and the approved environment allows them with `access.invitations`,
a person whom neither the roster nor an admitting group admits is admitted while they hold a live
admission by invitation.

1. **The start is refused** when `access.invitations` is given and the release declares no
   invitations, when `check_release` refuses the declaration, with UMF tables (SD-034 5.9),
   without `audit` and `identity` in the stores binding, without the jobs service principal, and
   where the release lists its jobs and `joined` is not one of them, and where the jobs service
   principal holds none of the roles the `joined` action names.
2. **The doors are asked in order:** the roster, the admitting groups, then invitations. An invited
   person is who the forwarded headers say; their own token is never held for them and never
   asked about, so they reach nothing that needs it. Their groups are none.
3. **Joining.** `GET /_batten/join` and `/_batten/join.js` serve a page that loads no other script:
   it reads the link token from the fragment, drops it from the address bar and posts it, with the
   given fields, to `POST /_batten/join`. That post needs the App's host and origin as any other
   does. With no fragment the page says to open the link in the email again. A refusal is the
   uniform `403` with the reason in the audit record only.
   - Before anything about the join is written, the host checks the link: a token or fields not
     well formed, an id no invitation has and a wrong secret are all `invitation_unknown`. It then
     reads the person's groups as at any other admission, with the token the request holds, unless
     a read is less than a minute old. A member of an admitting group, like a roster person, is
     refused `on_roster`; a read that fails refuses the join. These refusals, and `join_limited`
     for a person past five joins a minute, are recorded as `identity:refused`, at most ten a
     minute for each reason, so a stranger cannot fill the record.
   - The join is one step of the store, under the required row `identity:admitted`, whose every
     line names the invitation. Its first line is written before the store is asked; its last,
     with the permanent id, role and scope or the reason, within the store's step, so an
     admission whose last line cannot be written is not kept (`audit_unavailable`).
4. **The admission is read again** at most once a minute. A read that fails refuses that person
   only (`admitted_unavailable`); one that finds no live admission refuses them (`not_invited`).
   The roles are those of every live admission and the key is the permanent id `invited:<32 hex>`.
5. **`joined` runs as the jobs service principal** after each admission is first read, with the
   permanent id, the role, the scope and the given fields, keyed by the invitation and the user id
   so a second run replays the first. A run that fails is tried again at the next read, and the
   host log says how it ended (its status and code, nothing about the person).
6. `context.person` answers for an invited person seen in the last read, with the roles of their
   admissions; anybody else off the roster is `not_known`. Their entitlements are decided under
   their permanent id (CONTRACT-035). `context.invitations()` is bound with
   the store in the stores schema and the host's entitlements; a job host binds it without a
   caller, so a job may revoke, list and remove but not create.

**Table commands on the local host.** `LocalApplication` refuses an operation whose id starts with `tables.` (`operation <id> has a name of the table port`), as CONTRACT-015 does for a bundle; a call names only a declared operation, so a table command is never called directly, and the table port still checks the caller's `tables.<command>` grant.

**Admission by invitation on the local host ([SD-034](../solution-designs/SD-034-people-admitted-by-invitation.md) slice 7).** Fixture outside
people are entries of `LocalApplication.people` with `"outside": true` and an `email`; an entry
that also names roles or operations, or that a group in `memberships` lists, refuses
construction. They sign in to a local session like
anybody, and every call they make is refused until the door shared with the Databricks host
admits them.

1. **Off by default.** Without `LocalApplication.invitations` every call of `context.invitations()`
   is refused `not_enabled` and there is no join route. Giving it where the application declares no
   `invitations` refuses construction, as do a declaration `check_release` refuses, grants that
   name an undeclared operation or role, and a `job_subject` whose operations leave out `joined`.
2. **Joining.** `GET <app>/_batten/join` and `<app>/_batten/join.js` serve the same page as on
   Databricks; it posts to `POST <app>/api/_batten/join`, where the local session cookie is sent,
   with the loopback, host and origin checks of every local request. The checks, the limits, the
   record and the uniform `403` are those of the Databricks host. A person on the roster is refused
   `on_roster`.
3. **Holding.** An admitted outside person's roles are those of their live admissions, read again
   at most once a minute, and their operations those `LocalApplication.invitations.grants` give
   those roles. A grant may name `tables.<operation>`, the table command of a declared operation, so
   that on a shared table installation an invited person may call it. Their entitlements are decided under their permanent id (CONTRACT-035). They are
   left out of the directory and of the realtime audiences.
4. **`joined` runs as `job_subject`'s batch actor** after each admission is first read, as on
   Databricks.

**The local host on a shared table installation ([SD-035](../solution-designs/SD-035-a-person-added-while-the-host-runs.md) 3.8).**

1. **Installation.** `LocalRuntime.initialize(shared=True)` (`batten run --init --shared`) installs
   the tables on UMF's shared profile: they name no people and no memberships, the configuration
   gains `identityProfile` and, unless it names one, `identityHostLogin` `batten_tables_host`, and a
   new signing key goes to the key table and to `<data>/identity-key`, readable by its owner only.
   Group roles refuse it. Without the flag a configuration naming the shared profile is refused, and
   an existing data directory is refused either way and left as it was.
2. **Start.** The profile is read from the data directory. The start is refused when the key file is
   missing, is not a regular file of this user, or may be read or changed by anybody else, and when
   the host login can reach the key table. The host connects as the host login, never as the
   cluster's owner, and logs the key's id and fingerprint, never the key.
3. **Permanent ids.** Each development identity (an entry of `LocalApplication.people` that is not
   outside) gets `local:<32 hex>`, minted the first time the host opens with it and kept in
   `deployment.json` under `permanentIds`. An outside person's id is their admission's
   `invited:<32 hex>`. Each table call is signed for that id, with the person's roles; the job
   subject's batch actor signs as the job subject's id and records no first admission. Only the local
   host signs a `local:` id; the Databricks host refuses a call its resolver names one for.
4. **First admission.** `initialize(shared=True)` creates the stores schema `batten_store` with
   `audit` and `identity` in the local cluster. Every audit frame is committed there before
   `audit.jsonl`, and a person's first admission writes `people_seen` and `identity:first_admission`
   in one transaction (`path`: `development` or `invitation`), as in point 6a of the Databricks
   gate. The local host has no gate, so it records the admission at the person's first operation,
   before the operation runs. If it cannot be written the call is refused.

A major version changes only for a breaking change; additive changes keep the same
major. A provider lists the majors it supports in the inventory.

## Precedence and Compatibility

Owner rulings and PRD govern scope; this contract governs the proposed public
surface. ADR-005 governs `sdk` compatibility. Core and all installed module
capability interfaces are checked independently of embedding-host product versions.
An unknown required component is `capability_unavailable`; an unknown optional
payload is retained and has no side effects.

## Error Semantics

| Condition | Error / Outcome | Retry | Recovery Expectation |
|-----------|------------------|-------|----------------------|
| Call before running or during shutdown | `host_not_running` | After ready/new host | No operation executes. |
| Missing/incompatible required provider | `capability_unavailable` / `capability_incompatible` | After config/cohort repair | Application is not ready; unrelated admitted applications follow host failure policy. |
| Core/provider dependency cycle | `component_cycle` | No | Fix declared composition; do not guess an order. |
| SDK mismatch | `sdk_mismatch` | No | Rebuild or use a compatible cohort before import. |
| Permission or actor refusal | `denied` | After access changes | Record safe identifiers and reason; no provider effect. |
| Invalid component or operation input | `invalid` | Correct input | Module-owned validation identifies safe field names. |
| Lifecycle deadline exceeded | `timeout` with retained-resource report | Explicit reconciliation | Preserve actual outcome; never imply resources have stopped. |

Provider failures return safe domain outcomes; private exception bodies never
become public errors. Cancellation after a possible effect MUST retain uncertainty
until the owning provider resolves it; the host cannot manufacture a successful rollback.

## Examples

Illustrative API usage; no implementation is authorized by this example:

```text
services = HostServices(explicit reviewed protocol bindings)
host = create_host(resolved_config, services)
async with host:
    admission = await host.admit(verified_artifact_reference)
    outcome = await host.invoke(actor_bound_declared_operation)
report = await host.aclose()  # repeated close remains safe
```

## Non-Normative Notes

No ontology-specific core capability is needed. A generic component dependency
graph is enough to know that a provider must be ready before its consumer and
cannot retire while a dependent still needs it. The ontology module explains
why a native relationship creates that dependency.
