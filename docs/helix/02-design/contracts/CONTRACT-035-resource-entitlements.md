---
ddx:
  id: CONTRACT-035
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: FEAT-003
      kind: derived_from
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-012
      kind: informed_by
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-032
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: ADR-022
      kind: informed_by
    - id: SD-010
      kind: informed_by
---

# CONTRACT-035: Resource entitlements

**Contract ID**: CONTRACT-035
**Type**: host capability, built in portable `batten`, enforced by the host
**Version**: 0.1.0; capability `batten.entitlements/1`
**Related**: [CONTRACT-001](CONTRACT-001-public-host-api.md) (operations and the gate),
[CONTRACT-027](CONTRACT-027-permission-requests.md) (what an application may use),
[CONTRACT-032](CONTRACT-032-operations-as-model-tools.md) (tools),
[CONTRACT-033](CONTRACT-033-agent-sessions.md) (agent sessions and policy),
[SD-010](../solution-designs/SD-010-tether-agent-execution.md) section 4 (scope resolved from data)
**Status**: Built. The declaration, the rows, `decide`, the check in `Host.invoke` and conformance
cases 1 to 5 and 8 to 11 are tested on local PostgreSQL 18, on the local hosts and on the
standalone and embedded Databricks hosts. The binding to agent sessions, with cases 6 and 7, is
tested with rows in memory. An application can declare the row-level backstop of rule 6 in its UMF
model and keep it current while it runs (`batch_tables`), tested on `LocalTables` and
`HostedTables`. None of it has run on a workspace. A release of an application's own operations
declares them in its manifest
([SD-012](../solution-designs/SD-012-application-operations-on-databricks.md)).

## Purpose

Batten already decides two things:
- which operations a person's roles allow (`IdentityProvider.check(actor, operation)`);
- which capabilities an application may use (the permission ledger, CONTRACT-027).

It does not decide which **instances** a person may touch. Questions such as "may this person read
this document", or "may this group act in this workspace", are left to each application. Every
application then re-implements them, and a second surface (an agent tool, a GraphQL read) can
forget them.

Authorization is a platform concern. This contract makes resource entitlements a Batten concept:
- a **subject** (a person or a group);
- may perform an **action**;
- on a **resource** (a kind and an id, or every resource of a kind).

Everything else is denied. The host enforces this before an operation runs and inside an agent's
policy. The application supplies only its data and its resource kinds.

## Scope and Boundaries

- **In scope:**
  - the entitlement model;
  - its storage as UMF records;
  - the decision function;
  - enforcement at `Host.invoke` for operations that declare a resource;
  - the binding to Tether's `Policy` (CONTRACT-033);
  - scope checks resolved from data;
  - typed refusals;
  - audit;
  - deny by default for operations on every host (rule 7).
- **Out of scope:**
  - which capabilities an application may use (CONTRACT-027);
  - how people are admitted to the host (roster, groups; CONTRACT-001 and the Databricks
    identity);
  - row-level enforcement in the database itself, which stays UMF row policy (rule 6 says how the
    two meet);
  - conditions evaluated over record contents beyond the resource's parent, such as "not the
    record's own owner". An application expresses those in its operation or its policy hook.
- **No domain vocabulary.** Resource kinds and actions are names the application declares
  (`workspace`, `document`, `request`, `read`, `decide`). Batten interprets none of them.

## Normative Surface

### Declaration

Interface `{id: batten.entitlements, version: '1'}`. The settings are:

| Key | Rule |
| --- | --- |
| `kinds` | Resource kinds: `{id, parent?, resolve?}` |
| `kinds[].id` | `[a-z][a-z0-9_]{0,62}` |
| `kinds[].parent` | Optional parent kind, so a resource can belong to a container, for example `document` in `workspace`. Depth is at most 4 |
| `kinds[].resolve` | A declared query operation that, given an id, returns `{id, parent_id?}` read from the record. Required when the kind has a parent, and when an operation's `resource` names the kind |
| `actions` | The action names the application uses, `[a-z][a-z0-9_]{0,62}` |
| `grants` | The UMF record holding entitlement rows (below), default `entitlements` |
| `held_action` | The action required on every held resource at every agent gate, default `read` |

An operation may declare the resource it acts on in its manifest entry:

```text
resource: {kind: <kind>, input: <input field holding the id>, action: <action>}
```

An operation that declares none is not checked by this contract. Rule 7 still applies.

An operation with a `resource` takes no GraphQL selection, because a selection names records
outside the inputs. A lookup of an earlier outcome (`observe`) that carries no inputs is refused
`resource_required`; retry with the same key instead.

**What `resolve` answers.** The host calls it as the caller, with `{id}`, and it is recorded as a
call of its own.

| Answer | Meaning |
| --- | --- |
| `succeeded` with `id`, and `parent_id` when the kind has a parent | The record. `parent_id` is null for a record with no parent; leaving it out refuses `entitlement_unavailable`, because an exclusion on the parent would be missed. An `id` that differs from the one asked for refuses `not_entitled` |
| `not_found` or `denied` | `not_entitled`. This also holds for a parent the caller cannot read, when that parent's kind has a parent of its own. A top container reached as a parent is not resolved, because nothing above it could exclude the caller, so whether the caller can read it does not matter |
| Anything else | `entitlement_unavailable` |

**Where it is declared.**
- A local application passes the settings as `LocalApplication.entitlements`, and `resource` on
  each `Operation`.
- A prepared release puts both in `capabilities.json`: `entitlements` (the settings) and
  `resources` (`{<action>: {kind, input, action}}`). The actions its kinds name as `resolve` run in
  the app engine as reads: in a read-only transaction, with no key and no receipt, and an answer that
  asks for a write is refused. `grants` names one of the release's records.

### Entitlement rows (UMF records)

Each application declares one UMF record with this shape. The host reads it as the application's
batch actor; people never read it directly.

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | text | Row id |
| `subject_kind` | `person` or `group` | Who |
| `subject` | text | For a person, their permanent id: `workspace-user:<workspace user number>`, `invited:<32 hex>`, or on the local host `local:<32 hex>`; for a group, the id the host's identity provider reports |
| `action` | text | A declared action, or `*` |
| `resource_kind` | text | A declared kind |
| `resource_id` | text | An id, or `*` for every resource of the kind |
| `effect` | `allow` or `deny` | A deny row is an exclusion |
| `expires_at` | timestamp with time zone, optional | Ignored after this instant |

The columns have these names. The record's policy must let the batch role `select`, and the login
of a hosted database must be allowed to `SET ROLE` to that role. For UMF tables no install grants
it: an operator runs `tables-migrate --grant-batch` once, and a host that declares entitlements does
not start without it. Provisioning a prepared release grants it for the store's own batch role,
and only when the release declares entitlements. In a prepared release the store reads every
record as one role, so its own code must not return these rows to a person.

A row that names an undeclared kind, action or effect refuses each call it might apply to with
`entitlement_unavailable`, because it may be an exclusion with a misspelled name. Check constraints
on the record keep such rows out.

A `person` row whose `subject` is not of a permanent id's form (a login, `user:<email>`,
`fabricated:<login>`) is treated the same way: it cannot be matched to anybody, and a deny written
that way must not fail open, so every call on a resource it names is refused
`entitlement_unavailable`. A well-formed id that no installed person holds is accepted and matches
nobody. UMF's check expressions (0.10.24) cannot state a pattern, so the record cannot refuse such a
row at the write; the host does it when a call reads the row, and at start the local host and a
Databricks host serving UMF tables with an application `execution` read the record as their batch
identity and refuse to start while any `person` row has a malformed `subject`, naming the count
(SD-042 section 7). A prepared release's store and the bundled-app runner have no such start check
and refuse only at decision time.

A seed set cannot hold a `person` row: it is installed before any person's id exists. The local
host refuses it when it initializes the installation; an application writes its person rows after
the host opens, as its batch role, naming people by `LocalRuntime.person_id(login)` or by the map of
installed people its `execution` receives (hosted installs already refuse every seed set).

The application writes rows through its own operations. That is how a workspace owner adds a
member, or an administrator excludes someone.

### Decision

```text
decide(actor, action, kind, id) -> Decision(allowed, reason)
```

1. **Subjects.** A set of typed pairs: `(person, <the person's permanent id>)`, plus `(group, <id>)`
   for each group the host's identity provider reports for the actor. The permanent id is the string
   the host signs for the person on a shared installation and puts in `OperationCall.person_id`, on
   every host and every profile (SD-042): `workspace-user:<workspace user number>` for a roster or
   group person on Databricks, `invited:<32 hex>` for a person an invitation admits, and
   `local:<32 hex>` for a local development identity. It is not the sign-in subject
   (`Actor.subject`), which is only what an administrator types. When the host cannot tell the
   permanent id the call is refused (rule 5). Groups come from:
   - verified workspace groups on Databricks (`hosting/databricks/identity.py`, `effective`);
   - the roster's groups locally (`memberships`, or a fixture actor's `groups`). Roles are not groups.

   Groups that were never read, could not be read, or are older than two verification windows are
   unknown, which is a failure (rule 5), not an empty set. A Databricks host that does not verify
   tokens cannot read them, so it refuses to start a release that declares entitlements.

   A batch actor is decided by its declared job grants, not by this table.
2. **Matching.** A row matches when the pair `(subject_kind, subject)` is in that set. Both parts
   must match, so a person whose subject equals a group's id never matches that group's rows. Its
   action must also equal the action or be `*`, its kind must equal the kind, its id must equal
   the id or be `*`, and it must not have expired.
3. **Containers.** The resource's parent chain, obtained through `resolve`, is checked too. A row on
   an ancestor applies to its descendants. A `deny` anywhere in the chain wins.
4. **Outcome.**
   - Any matching `deny`: refused, `excluded`.
   - Otherwise any matching `allow`: allowed.
   - Otherwise: refused, `not_entitled`. **Deny is the default.**
5. **Failure.** A failed resolve or row read refuses with `entitlement_unavailable`. It never
   allows.
6. **No caching beyond one invocation, with three exceptions.** A revoked or added row takes effect
   at the next call. The exceptions are in an agent session: the read gates of a person's stream
   that follows it (owner, 2026-12-15), a turn's own gates, and the read gates of a turn's result
   (both owner, 2026-12-16). Each may reuse an allowed decision on a held resource for less than one
   second (Binding to Tether, below).

### Enforcement at `Host.invoke`

For an operation that declares `resource`, `Host.invoke` does the following after the identity
check and before the provider runs:
1. Read the id from the declared input. A missing id refuses `resource_required`.
2. Resolve the resource **from data**, through the kind's `resolve` operation run as the caller.
   An id the caller cannot read and an id that does not exist both refuse `not_entitled`, so the
   answer does not reveal which records exist.
3. Call `decide`. A refusal goes through the host's refusal path, so it is audited with its code
   and the provider never sees the call.

This covers every surface that calls the operation: the browser, GraphQL, scripts and agent tools.
A plain call carries no held scope. The held-scope comparison is the agent binding's (below).

### Binding to Tether (CONTRACT-033)

`batten.tether` calls the application's optional `authorize(AgentRequest) -> bool` hook:
- at every Tether gate, with Tether's action and resource, the session and its held scope;
- before every tool dispatch, with action `dispatch`, the agent, the operation and the validated
  arguments.

Without a hook, what the ledger and the agent's roles allow (checked at every model step) is
allowed. A hook that raises is a denial, never an allow.

When an application declares `batten.entitlements`, batten installs the entitlement check as this
hook, ahead of the application's own hook if it supplies one. Both must return true. The check
answers in two ways.

**Held scope, at every gate.** The actor must still hold an action on every resource in `held`
(for example the workspace a session is pinned to). The action required on held resources is
fixed:

| Tether action | Action checked on each held resource |
| --- | --- |
| `read_session`, `read_call_payload`, `call_model`, `retrieve`, `call_tool`, `approve`, `resume`, any other | `held_action` from the settings, default `read` |
| `dispatch` | `held_action` on each held resource, then the operation's declared action on the record (below) |

How a refusal reads depends on the gate that detects it:
- **At a policy gate** (every Tether action, including `call_tool`), it reads `policy_denied`, or
  `policy_unavailable` when the check failed.
- **At dispatch** (the provider's `before_call`, after Tether's `call_tool` gate), it reads
  `x.batten.denied`, or `x.batten.policy_unavailable` when the check raised.

A revoked held scope is normally detected at the turn's first policy gate one second or more after
the revocation, if not sooner, but it can first be detected at dispatch, which always asks. Either
way the audit frame carries `not_entitled`.

**The record, at dispatch only.** For a tool whose operation declares `resource`, the check:
1. reads the id from the arguments;
2. resolves the record as the actor through the kind's `resolve`;
3. compares the resolved parent chain with the held scope (`outside_scope`). The record is in
   scope when it, or one of its parents, is one of the held resources. A session that holds
   nothing skips this step, so `decide` alone answers, as for a plain call. `decide` allows a
   batch actor without resolving the record, so in a session that holds something its call is
   `outside_scope`;
4. calls `decide` on the record (`not_entitled`, `excluded`).

This refusal concerns only the record, while the held scope is still valid. The provider returns
it as Tether `Refusal` `x.batten.denied`, because the hook is boolean. Nothing is invoked.

Every refusal writes the batten reason (`outside_scope`, `not_entitled`, `excluded`,
`resource_required`, `entitlement_unavailable`) to the `Observations` frame, with the resource's
kind and id and the action. At dispatch the frame is `agent:refusal:<agent>`. At a policy gate it
is `agent:refusal:unknown`, because Tether's request does not name the agent. `Host.invoke` checks
the same record again if the call goes ahead.

The binding reads the entitlements from the host itself, so an application cannot leave the check
out. Each gate resolves and decides every held resource again, except in a running turn, in a
read of its result and in a follower's stream.

**A turn's own gates.** Tether asks many policy gates in one turn, so those gates may reuse a
decision on a held resource:
- only a policy gate about the turn's own session, asked inside the turn or by the `send`,
  `confirm` or `resume` that starts it;
- only an allowed decision. A refusal or `entitlement_unavailable` is never reused;
- for less than one second from when the decision was asked. Reusing it does not extend it;
- for the same actor, session, held resource and turn. A new turn starts with nothing.

A dispatch reuses nothing: it decides every held resource and the record the call names each time.
A revoked row therefore refuses a running turn at its first policy gate one second or more later,
and any dispatch, any new turn and any other read at once.

**The result of a turn.** `TurnHandle.result()` waits for the turn and then asks many read gates
from outside it. The gates of one call may reuse a decision under the same rules. Each call starts
with nothing and shares nothing with the turn, with a stream or with another call. A call that
waited one second or more decides again after the wait. A revoked row therefore refuses a call that
is already running at its first gate one second or more later, and a new call at once.

**A follower's stream.** Tether asks several read gates for every event it shows a person who
follows a session, so those gates may reuse a decision:
- only for `read_session`, asked for an in-process `follow` or the `/events` route. It shares
  nothing with a turn or with a read of its result. Every dispatch decides again each time, and so
  does every read other than these three;
- only an allowed decision. A refusal or `entitlement_unavailable` is never reused;
- for less than one second from when the decision was asked. Reusing it does not extend it;
- for the same actor, session, held resource and stream. A new stream starts with nothing.

A revoked row therefore ends a follower's stream at its first event one second or more later.

In all three cases the application's own hook is still asked, and Tether still records its decision,
at every gate.
What the stream records is in [CONTRACT-033](CONTRACT-033-agent-sessions.md#audit).

**One gate for one read-back.** "Every gate" means every gate Tether asks, not every message read.
Tether asks one `read_session` gate for one load of the session's stored messages, and records it
with their number and their first and last position (owner, 2026-12-17; Tether 0.4.1,
[tether #115](https://github.com/DocumentDrivenDX/tether/issues/115)). The gate decides the held scope as any other does, under the reuse rules above,
and a refusal or `entitlement_unavailable` refuses the whole load. A row revoked during a load is
noticed at the first gate after it that may not reuse an earlier answer. The other conditions are in
[CONTRACT-033](CONTRACT-033-agent-sessions.md#audit).

### Rules

1. Deny by default: no matching allow row means no access.
2. A deny row overrides any allow, at any level of the parent chain.
3. Entitlements narrow what roles allow. An operation still needs its role grant
   (`IdentityProvider.check`), and an application still needs its ledger grant.
4. Resolution reads the record; the caller's inputs never decide the parent or the scope.
5. Every refusal is audited with actor, action, kind, id and reason, never record contents.
6. **Row policy as the backstop.** The protected record's UMF row policy should agree with the
   decision, so a read that bypasses `Host.invoke` still sees only permitted rows.
   - UMF row rules **cannot negate**, so an exclusion (deny row) cannot be written as a native row
     rule. The backstop is a batch-written access record: allow rows minus deny rows, recomputed
     when rows, group members or parents change. A `related` rule on the protected record matches
     it, and a `via` rule guards records that hang off the protected one.
   - The access record holds one row per resource and **person**, under the person's owner value:
     their native role name on an installation with a database role per person, their permanent id
     when it is shared. That is what an `owner` rule compares. On a per-person installation the map
     `execution(tables, people)` receives gives each native role its `InstalledPerson` (`id`, the
     permanent id a grant names, and `login`, the sign-in subject), so an application matches grant
     subjects to roles through it; the map is empty on a shared installation. Group grants are expanded to their members. A
     group row would readmit a member who is excluded.
   - The person needs `select` on their own access rows, because PostgreSQL applies the access
     record's policy inside the rule. Only the batch identity writes it.
   - The application writes it while it runs. It lists the table commands in the capability
     setting `batch_tables` (`{"writes": [...], "reads": [...]}`), and a hook runs them with
     `context.batch_tables()`. A listed write is refused to every caller of the table port, so
     a person's call never reaches it. A listed read stays available there, and runs as the
     person under their own row rules, never as the batch identity. An unlisted command
     never runs as the batch identity. Each use and each refusal is recorded as
     `tables:batch:<command>` under the caller whose operation ran the hook. The next read sees
     the change.
   - The batch write commits apart from the operation's own write. To stay closed when one of
     them fails, remove access before recording an exclusion, and record a grant before adding
     access.
   - An update that meets no visible row is `applied` with a count of 0. The operation must read
     the count.
   - Proved on UMF 0.10.20 for `LocalTables` and `HostedTables` (`tests/relational/test_row_rules.py`).
     A `jsonb` column is guarded with its row, but no rule can look inside it, so a scope key needs
     a column of its own. The pinned table operations cannot carry a `json` field at all, and the
     install refuses one; keep the document in a text field until they can.
7. **Operations deny by default on every host.** The owner decided this on 2026-12-14: it applies
   now, to the standalone and embedded Databricks hosts and the local hosts, with no grace release.
   - Every host that serves a prepared release reads one grant map, built when the release is
     prepared (`packages/batten-local/src/batten/hosting/local/_grants.py`). An operation absent
     from the map is refused before dispatch, also as a job function. An empty map allows nothing
     except the session snapshot.
   - An action that names roles is refused, before any hook or app engine runs, for a caller who holds
     none of them: a person, a local fixture actor, or the service principal of a job.
   - An action that declares no `authorization` is absent from the map. An `authorization` of a
     kind UMF does not define refuses the whole release.
   - An action whose authorization is a policy rather than roles is "not narrowed by role" and
     still reaches the app engine, on every host. Entitlements may still narrow it.
   - The local prepared runner is not exempt.
   - The preparation script and each host's log name every action that will be refused.
   - Existing deployments may need a new release that declares grants. The
     [gap analysis](../gap-analysis-lakebase-databricks.md) lists what changes.

### Inviting to a resource

[SD-034](../solution-designs/SD-034-people-admitted-by-invitation.md) lets an application's
operations invite people into a role on one resource. The resource is checked here: every call of
`context.invitations()` asks `decide` for the action `invite` on its scope, as the caller. `create`,
`list` and `remove` ask it before anything is read or written. `revoke` must first read the
invitation to learn its scope, then asks it before anything is written; an id that does not exist
and one whose scope the caller may not invite to are both `invitation_unknown`, so the answer does
not say which invitations exist; the audit row keeps the real reason, `not_entitled` or `excluded`.
A batch actor is allowed, as everywhere in this contract.

Only the person themself creates an invitation: a batch actor, a service and a person actor with a
delegation (an agent acting for them) are refused `permission_denied`, because an invitation lets
somebody from outside in. A batch actor may list, revoke and remove.

`create` returns the link token, `<id>.<secret>`, once. It travels only in a URL fragment,
`<app origin>/_batten/join#<id>.<secret>`, a format batten owns, so that no server logs it. The
application sends that link or shows it, and never puts the token in a path or a query. What
`create`, `list` and `revoke` return is the invitation without the secret's hash, which stays in the
host's record.

A prepared release declares it in `capabilities.json` as `invitations`:

```text
invitations: {
  invitable: {<role>: {inviters: [<role>], scopes: [<kind>], sharedLink?: bool}},
  joinFields?: {<role>: [<field>]},
  joined: <operation>
}
```

- Every role and inviter is a role of the release, every scope is a declared `kinds[].id`, and
  `actions` includes `invite`. `check_release` in `batten.invitations` refuses anything else with
  `invalid_declaration`. The Databricks host calls it at start and does not start on a refusal
  (CONTRACT-001), as the local host does with its application's declaration; they are the only
  hosts that bind `context.invitations`.
- `joined` names a mutation with no `resource` that is not person-only. After a person joins, the
  host runs it as the batch actor, with `person` (the permanent id), `role`, `scope_kind`,
  `scope_id` and `fields`, and it writes the allow row, for the permanent id, that admits them to
  the resource.
- The operator allows invitations per deployment (`access.invitations`,
  `{"enabled": true, "maxLifetimeDays": 1..365, "maxUses": 1..10000}`, read by
  `parse_allowance`). Without it every call is refused `not_enabled`.
- With a permission ledger bound, the declaration asks for one permission,
  `invitations/admit/people`, of risk `external`, whose parameters are the whole declaration.
- Each call is audited as `invitations:create`, `invitations:revoke`, `invitations:list` or
  `identity:removed`. Every row of the call, refusals included, names what it is about: for
  `create` the role and scope, then the new invitation's id; for `revoke` the invitation, then its
  role and scope; for `list` the scope and the count; for `identity:removed` the permanent id
  removed, the scope and how many admissions ended. A removal that ends none is still written, with
  `removed=0`. A value the caller gave is percent-encoded so it fills one field. No row holds the
  link, the secret or an address. A call whose start cannot be recorded does not run.

## Error Semantics

| Condition | Outcome code |
| --- | --- |
| No matching allow row, or the resource is unreadable or absent | `not_entitled` |
| A matching deny row | `excluded` |
| Resource outside the held scope | `outside_scope` |
| Declared resource input missing | `resource_required` |
| Resolve or row read failed | `entitlement_unavailable` |
| Unknown kind or action in a declaration | construction `invalid_declaration` |
| Unknown kind, action or effect in a row | `entitlement_unavailable` |

## Conformance

These are CI tests on local PostgreSQL with fabricated people and groups.
1. **Desk, allowed.** The approval desk declares kind `request`, action `decide`, and an allow row
   for group `reviewers` on `request:*`. A reviewer's `decide` succeeds.
2. **Desk, deny by default.** A person in no group with an allow row is refused `not_entitled`, and
   the provider is not called.
3. **Desk, exclusion.** A deny row for one reviewer on one request refuses `excluded` for that
   request only.
4. **Unavailable.** A failing row read refuses `entitlement_unavailable`, and nothing runs.
5. **Missing input.** A missing id input refuses `resource_required`.
6. **Scope from data, on a test kind with a parent.** `item` in `workspace`, in an agent session
   holding `workspace:A`:
   - a tool call on an item whose record says workspace `B` is refused at dispatch with
     `x.batten.denied` (audit `outside_scope`), even when the arguments claim `A`, and nothing is
     invoked;
   - a tool call on an item in `A` that has a deny row of its own is refused at dispatch with
     `x.batten.denied` (audit `excluded`), while the session goes on.
7. **Held-scope revocation.** After the allow row on `A` is removed:
   - a new turn is refused `policy_denied` at once, and a running turn at its first policy gate (a
     model step, or Tether's `call_tool` gate) one second or more after the removal;
   - a revocation first detected at dispatch (removed after the `call_tool` gate passed, before
     `before_call`) is refused `x.batten.denied`, and nothing is invoked;
   - in both cases the audit frame carries `not_entitled`.
   - a person following the session sees no event that comes one second or more after the removal,
     while a dispatch, a new read of the turn's result and any other read are refused at once.
   - a turn with many gates inside one second resolves each held resource once for all of them, and
     again at each dispatch. One read of the turn's result inside one second resolves it once.
8. **Subject kinds.** A person whose subject equals the id of a group with an allow row is refused
   `not_entitled`.
9. **Plain call.** The same operation called from the browser, with no held scope, is decided by
   entitlements alone. A refusal is `not_entitled` in the operation outcome.
10. **Empty grants.** A standalone and an embedded Databricks deployment with no grants each refuse
   every operation except the snapshot. In a release that mixes an action with no `authorization`,
   one with `roles` and one with `policy`, the local prepared runner and both Databricks hosts
   refuse the first before dispatch and still dispatch the `policy` action.
11. **Backstop.** A direct table read through `TablePort` returns only rows the access record
    permits.

## Who needs it

- The approval desk: who may decide which requests, with a reviewer excluded from one request.
- A support desk: agents may read only the accounts of their team's workspace.
- A research workspace: members of a project may read its documents, and an agent session pinned
  to the project cannot read another project's documents.

## Open Questions

1. Should UMF gain a negating row rule (`not` or `except`), so that exclusions are enforced
   natively? The batch-written access record works as the backstop (rule 6), but it is only as
   fresh as its last recompute.
2. *Decided, 2026-12-14:* operations deny by default on every host now (rule 7).
3. Should the entitlement rows live in each application's schema (this contract) or in the host's
   store schema (ADR-021), shared by every application on the host?
4. Should the application hook return a reason as well as a boolean, so a refusal at dispatch can
   read `x.batten.<reason>` instead of `x.batten.denied`? Today the reason is in audit only.
