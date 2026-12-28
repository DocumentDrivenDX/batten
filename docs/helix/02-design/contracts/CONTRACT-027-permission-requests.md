---
ddx:
  id: CONTRACT-027
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-010
      kind: informed_by
    - id: CONTRACT-025
      kind: informed_by
  schemas:
    - id: batten.permissions.records
      version: "0.1.0"
      title: Permission request and decision records
      path: docs/helix/02-design/schemas/permission-requests.schema.json
      schemaFormat: json-schema
---

# CONTRACT-027: Application permission requests

**Contract ID**: CONTRACT-027
**Type**: host capability and operator workflow, built in `batten.permissions`
**Version**: 0.1.0; capability `batten.permissions/1`
**Related**: CONTRACT-004 (host profiles), CONTRACT-010 (platform assets), CONTRACT-025
(headless browser), CONTRACT-009 (service binding), `batten.network.egress/1`

## Purpose

An application author is not trusted. A manifest can only ask for things: an egress host, a
secret, a model alias, a scheduled run as a service identity, a browser source. Today an
operator approves by writing a binding, and nothing records who asked, what was reviewed,
who agreed, or when it stopped being true. This contract makes the ask a durable request, the
answer a durable decision, and the host's admission and every later use depend on that
decision.

## Scope and Boundaries

In scope: deriving permission requests from a manifest, persisting them and their decisions,
routing them to the right approvers, binding approved ones, rechecking them at use, revoking,
expiring and auditing them.

Out of scope for version 1:

- **Runtime prompts.** An application cannot request a permission while running. Requests come
  only from a deployed manifest revision. This removes time-of-check gaps and prompt fatigue.
- **End-user consent.** A person letting an app act on their own data is a separate delegation
  system. This contract is operator and resource-owner approval of capabilities.
- **Provisioning.** Approving "this app may use the `crm-api` secret" does not create or
  reveal the secret. The operator's bindings (CONTRACT-004) say what `crm-api` resolves to.

An approval and a binding are two separate facts. A request can be approved and unbound, and the
application is then refused with `permission_unbound`, not silently started.

Built in `batten.permissions`; see [the guide](../../guide/developer/permission-requests.md). Differences from the design: the ledger is an event log with the projections folded in the process rather than stored tables; `GrantSet`, not `grants`, is what admission reads, and `PermissionBindingConfig` carries one; `permission_unbound` is the existing admission refusal of the unbound capability, not a new code; the use-time check covers vector, messaging, realtime, notifications, model, governed data, platform assets, egress (host and secret pairing, per request), secrets (`secrets/use`) and jobs (`jobs/run-as`, including each schedule firing in the local supervisor), graph writes (`graph/write/<graph>`, apart from the graph's reads), ontology (`ontology/read/<module>`, `ontology/invoke/<action>`) and service use (`services/consumer/<consumer>`, one request for the declared consumer because the catalog is operator-supplied) and asking about a person (`people/read/roster`); `default_allow` with `LOCAL_POLICY` approves every request as `local-default` for local use and a normal-policy ledger refuses it; the grant ID is not yet in the audit frame; the approver interface is the operator CLI (`batten-databricks permissions`) and a minimal approval app (`batten.asgi.approval`, with a Databricks wrapper as its own app) whose roles are a static operator-approved table, and there is no notification. A `version` on a pending request counts the events about it, and `decide` must name it.

## Normative Surface

`permission-requests.schema.json` owns the serialized records.

### Permission keys

Each capability turns its declarations into zero or more permission requests by a pure function
of the manifest. The key is `<capability>/<kind>/<id>`, with `params` canonicalized (sorted-key
JSON) and hashed. A decision binds to the key, the params digest and the application artifact
digest, never to a display name or free text.

| Capability | Permission (kind) | Risk class | Params | Default approvers |
| --- | --- | --- | --- | --- |
| Egress | `egress/host/<host>` | external | methods, limits | operator |
| Egress, public fetch (CONTRACT-029) | `egress/public/<connection>` | external | hosts (any public), port 443, GET, per_minute, limits | operator |
| Egress + secrets | `secrets/send/<purpose>@<host>` | credential | purpose, host | operator and secret owner |
| Egress as the person | `egress/person/<audience>@<host>` | credential | audience, host | operator and secret owner |
| Secrets | `secrets/use/<purpose>` | credential | purpose | secret owner |
| Headless browser | `browser/source/<id>` | external | hosts, formats, limits | operator |
| Pinned executables | `executables/tool/<id>` | external | argument prefix, timeout, network | operator |
| Model | `model/alias/<alias>` | data | alias, window budget | operator |
| Notifications | `notify/channel/<id>` | external | recipient scope, rate | operator |
| Realtime | `realtime/channel/<id>` | routine | audience | operator |
| Jobs, schedules | `jobs/run-as/<function>` | standing | service identity, cadence | operator |
| Governed data | `governed/table/<table>` | data | columns, operations | data owner |
| Governed data | `governed/statement/<id>` | data | exact text, tables, parameters, limit | data owner |
| Platform assets | `platform/requirement/<id>` | data | access, release | resource owner |
| People | `people/read/roster` | data | none | operator |
| Identity directory | `directory/read/<self, people, groups or members>` | data | none | operator |
| Services | `services/use/<requirement>` | data | export | provider owner |
| Messaging, vector, graph | `<cap>/resource/<id>` | routine | quota | operator |

Risk class sets the routing: `routine` may be auto-approved inside an operator envelope;
`external`, `data` and `standing` need a named approver; `credential` needs two distinct
approvers. A request names the risk class its capability assigns; an application cannot choose it.

### Records

- **Request** `{id, application, revision, artifact_sha256, key, params, params_sha256,
  required, risk, requested_by, requested_at, rationale}`. `id` is the digest of
  `(application, artifact_sha256, key, params_sha256)`, so resubmitting is a no-op.
  `rationale` is author text. It is displayed inert (escaped, length-capped, never parsed)
  and never used to route or decide.
- **Decision** `{id, request, outcome, approver, role, decided_at, conditions, expires_at,
  note, expected_version, identity}`. `outcome` is `approve` or `deny`. `identity` is how the
  approver was identified: `workspace`, `headers` or `policy`. `conditions` may only **narrow**
  the request, and only for the fields a use-time reader enforces: `columns` on a governed
  table, `methods` on an egress host and `per_minute` on the public-fetch connection; a condition on any other field is refused as
  `invalid_request`. The resulting grant shows both the request and the narrowed params. A
  decision cannot widen.
- **Grant** `{id, request, params, valid_from, valid_until, decisions}` derived from the
  decisions that satisfy the request's approval rule. What the host consults.
- **Event** `{seq, at, kind, subject, actor, previous_hash, hash}`. The ledger is an append-only
  event log with a hash chain; requests, decisions and grants are projections of it.

### States

```text
pending -> approved -> (expired | revoked | superseded)
pending -> denied
pending -> withdrawn      (author removed it from a new revision)
approved -> carried       (identical key and params in a new revision, if policy allows)
```

A terminal state is never reopened. Reapproval is a new request. `revoked` and `expired` apply
at the **next authorization boundary**, not at the next restart.

### Approval rules

1. **No self-approval.** The approver is never the requester, the artifact's author, or an
   identity the author controls (compared by verified subject, not by role name). A decision
   records how its approver was identified: `workspace`, `headers` or `policy`.
2. **Routing by class.** Each class names the roles that may decide and how many distinct
   approvers are needed. `credential` needs two. A role is scoped to what it owns: a data owner
   approves tables they own, not egress.
3. **Exactness.** Approval covers the exact params digest and artifact digest. A new artifact
   revision creates new requests. A request identical in key and params to a live grant is
   `carried` only when the application identity and owner are unchanged and policy allows; a
   widened request is new and is shown as a diff against the existing grant. A grant that
   narrows a field no use-time reader enforces is not carried; its request is reviewed again.
4. **Optimistic concurrency.** `decide` carries `expected_version`; a stale one is
   `approval_conflict`. A repeated decision with the same `id` returns the original.
5. **Envelopes.** An operator may record a standing envelope for a class (for example hosts
   matching a pattern, a ceiling on a model budget). A request inside it is approved by
   `policy:<envelope id>@<revision>`, recorded as the approver. Editing an envelope never
   changes existing grants and is itself an audited event.
6. **Deny rules win.** A deny envelope (private ranges, cloud metadata, an operator-banned
   host) denies without review and cannot be overridden by an approver.
7. **Expiry.** `external`, `credential` and `standing` grants carry a `valid_until` (default
   90 days). Expiry is announced to approvers ahead of time and makes the next use fail.

### Admission

At deploy, the host extracts requests from the manifest, persists them, and evaluates the
application:

```text
declared -> requests persisted -> every required permission approved and bound? -> admitted
                                     |no                       
                                     v
                       awaiting_approval: refused with permission_pending
```

Optional permissions that are not granted leave their feature inactive; the application starts
without them. A required permission that is pending, denied, expired, revoked or unbound
refuses the whole application, with the list of items and states visible to the author at the
level of the manifest's own declarations. The author never sees operator bindings, resource
addresses, other applications or who else uses a resource.

Granted permissions are turned into the bindings (`Caps.approved_hosts`, `Caps.secret_hosts`,
model aliases, the browser's host list) by the host from the operator's catalog, so the bindings
are derived from grants and never edited by an application. The host refuses to start with
`permission_denied` unless the approved `browser/source/<id>` grant lists every host of that
source's binding, compared as exact strings.

### Use

Every capability's authority check (`ScopeAuthority.check`) consults the ledger projection for
the grant that covers the call, by key and params, with a monotonically increasing
`ledger_version`. A cached grant is valid only until the version changes; revocation therefore
takes effect on the next call. Long-running work follows the capability's own cancellation
policy and is never extended by a revoked grant. The audit frame gains the grant ID: outcome
only, never bodies or values.

### Persistence

Version 1 stores the ledger in SQLite (WAL, `BEGIN IMMEDIATE`, lazy schema) or, on a deployed
host, in PostgreSQL (`batten.postgres.permissions.PostgresEventStore`, ADR-021). Both keep
`events` (append-only; `seq`, `at`, `kind`, `subject`, `actor`, `body`, `previous_hash`, `hash`);
the projections `requests`, `decisions`, `grants` are rebuilt from events in memory. The head
hash is exported with each operator report so tampering with history is detectable.

The PostgreSQL store also keeps a head row per ledger and puts `key_id` and an HMAC-SHA256
`mac` on every event and on the head row. The key is held outside the database
(`BATTEN_LEDGER_KEY`). `append` locks the head, checks the chain from it and writes events and
head in one transaction; `read` verifies every MAC, that `seq` has no gap, and that the head
matches. A failed check is `ledger_unavailable` with detail `integrity` and callers fail
closed. A truncation that is replayed with an older valid head row against a freshly started
instance is not detected; the exported head hash is the check for that.

On a deployed host the approver acts through a separate app or the operator CLI, because a host
whose required permissions are pending does not start. Both read and append the same ledger; the
subject comes from the host's identity and the roles from an operator-approved table, never from the
request.

Nothing is deleted. Free text may be redacted (replaced by its digest) on legal request, as an
event. Retention of events is indefinite unless the operator's policy states otherwise.

### Interfaces

All I/O is async and takes a host-verified `context` (actor, roles, scope); a client cannot
supply an actor.

| Call | Who | Effect |
| --- | --- | --- |
| `extract(manifest)` | host | Pure: the application's permission requests. |
| `submit(application, revision, requests)` | host at deploy | Persists new requests; idempotent. |
| `pending(filter, page)` | approver | Requests the caller may decide, with the diff against the previous revision and current grants. |
| `decide(request, outcome, conditions, expected_version)` | approver | Appends a decision; may produce a grant. |
| `revoke(grant, reason)` | operator, owner | Ends a grant at the next boundary. |
| `withdraw(request)` | host on new revision | Marks requests the new manifest dropped. |
| `grants(application, revision)` | host | The projection admission and use consult. |
| `status(application, revision)` | author | Declared items and their state only. |
| `events(since, page)` | auditor | The chain, for export and verification. |

### Notifications

Approvers learn of new requests through `batten.notify`. The notification channel is operator
infrastructure, not an application permission, so approving requests never depends on an
application being allowed to notify.

## Precedence and Compatibility

CONTRACT-010's plan approval and CONTRACT-009's `may_bind` are decisions of the same kind, but
they are operator actions, not requests an application makes. In version 1 they stay separate
mechanisms with their own records; this ledger is the intended home, and they should converge on it (an apply approval becomes a `platform/apply/<package>`
permission with an expiry). Version 1 of this contract must not weaken either.

## Error Semantics

| Condition | Error | Retry |
| --- | --- | --- |
| Required permission awaiting decision | `permission_pending` | After a decision |
| Decision denied | `permission_denied` | After a changed revision |
| Grant ended or time limit passed | `permission_revoked`, `permission_expired` | After a new request |
| Approved but no operator binding | `permission_unbound` | After the operator binds |
| Approver is the requester or author | `approval_self` | No |
| Wrong role, or too few distinct approvers | `approval_insufficient` | After the right approvers |
| Stale `expected_version` | `approval_conflict` | After rereading |
| Too many open requests or revisions from one application | `request_limit` | After decisions or cleanup |
| Ledger unavailable | `ledger_unavailable` | Yes; callers fail closed |
| Operator command: the person is not on the approvers list | `approver_unknown` | After the list names them |
| Operator command: the sign-in does not verify | `approver_not_verified` | After signing in again |
| Operator command: `--as` names someone other than the signed-in person | `approver_mismatch` | No |
| Operator command: the database carries no installation marker | `installation_unmarked` | After the operator marks it |
| Operator command: the marker names another installation | `installation_mismatch` | No |

Every use fails closed: an unreadable ledger is a refusal, never a grant.

## Threats and Mitigations

| Threat | Mitigation |
| --- | --- |
| Author approves their own request | Verified-subject comparison; `approval_self`. |
| Approver misled by author text | Rationale is inert; review shows the structured diff only. |
| Approval used for something broader than reviewed | Exact key, params digest and artifact digest; decisions can only narrow. |
| Old approval replayed after revocation | Terminal states; `ledger_version` at use; new request needed. |
| Request flooding | Per-application caps on open requests and revisions; `request_limit`. |
| Colluding or compromised single approver | Two distinct approvers for `credential`; deny envelopes cannot be overridden. |
| History rewritten | Append-only events with a hash chain; exported head hash. |
| Stale cache keeps a revoked grant alive | Version-stamped projection checked on every call. |
| Orphan grants after an app is deleted | Grants of a removed application are suspended and listed for pruning. |
| Probing the operator's setup through refusals | The author sees only manifest items and states; refusals are uniform. |

## Open Questions

1. Whether two-person approval should also apply to `standing` grants.
2. How a resource owner outside this operator's organization approves (federated approver
   identity).
3. Whether `carried` should require a fresh review after a fixed number of revisions.
4. Whether group membership may add to the static approver table, and how a removed member loses a role.
