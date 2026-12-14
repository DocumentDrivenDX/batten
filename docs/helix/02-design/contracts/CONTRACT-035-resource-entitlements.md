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
**Status**: Proposed. Design only; nothing is built.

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
  - deny by default for operations on the Databricks host (rule 7).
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
| `kinds` | Resource kinds: `{id, parent?, resolve}` |
| `kinds[].id` | `[a-z][a-z0-9_]{0,62}` |
| `kinds[].parent` | Optional parent kind, so a resource can belong to a container, for example `document` in `workspace`. Depth is at most 4 |
| `kinds[].resolve` | A declared query operation that, given an id, returns `{id, parent_id?}` read from the record. Required when the kind has a parent |
| `actions` | The action names the application uses, `[a-z][a-z0-9_]{0,62}` |
| `grants` | The UMF record holding entitlement rows (below), default `entitlements` |
| `reasons` | Optional extra refusal reasons the application may return from its own policy hook, closed set |

An operation may declare the resource it acts on in its manifest entry:

```text
resource: {kind: <kind>, input: <input field holding the id>, action: <action>}
```

An operation that declares none is not checked by this contract. Rule 7 still applies.

### Entitlement rows (UMF records)

Each application declares one UMF record with this shape. The host reads it as the application's
batch actor; people never read it directly.

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | text | Row id |
| `subject_kind` | `person` or `group` | Who |
| `subject` | text | The person's subject, or a group id the host's identity provider reports |
| `action` | text | A declared action, or `*` |
| `resource_kind` | text | A declared kind |
| `resource_id` | text | An id, or `*` for every resource of the kind |
| `effect` | `allow` or `deny` | A deny row is an exclusion |
| `expires_at` | timestamp, optional | Ignored after this instant |

The application writes rows through its own operations. That is how a workspace owner adds a
member, or an administrator excludes someone.

### Decision

```text
decide(actor, action, kind, id) -> Decision(allowed, reason)
```

1. **Subjects.** The actor's subject, plus the actor's groups as the host's identity provider
   reports them:
   - verified workspace groups on Databricks (`hosting/databricks/identity.py`, `effective`);
   - the roster's groups locally.

   A batch actor is decided by its declared job grants, not by this table.
2. **Matching.** A row matches when its subject is one of these, its action equals the action or
   is `*`, its kind equals the kind, its id equals the id or is `*`, and it has not expired.
3. **Containers.** The resource's parent chain, obtained through `resolve`, is checked too. A row on
   an ancestor applies to its descendants. A `deny` anywhere in the chain wins.
4. **Outcome.**
   - Any matching `deny`: refused, `excluded`.
   - Otherwise any matching `allow`: allowed.
   - Otherwise: refused, `not_entitled`. **Deny is the default.**
5. **Failure.** A failed resolve or row read refuses with `entitlement_unavailable`. It never
   allows.
6. **No caching beyond one invocation.** A revoked or added row takes effect at the next call.

### Enforcement at `Host.invoke`

For an operation that declares `resource`, `Host.invoke` does the following after the identity
check and before the provider runs:
1. Read the id from the declared input. A missing id refuses `resource_required`.
2. Resolve the resource **from data**, through the kind's `resolve` operation run as the caller.
   An id the caller cannot read and an id that does not exist both refuse `not_entitled`, so the
   answer does not reveal which records exist.
3. If the call carries a **held scope**, compare the resolved parent chain with it. A resource
   outside the held scope refuses `outside_scope`.
   - A held scope is a `{kind: [ids]}` map that the host, never the caller, attaches to a call.
     It goes in a new optional field `held` on `ExecutionScope`
     (`packages/batten/src/batten/contracts/__init__.py:146`), which only the host builds.
     `batten.tether` sets it from the agent session's held scope (open question 5).
   - The model never supplies it, and a tool argument cannot name it.
4. Call `decide`. A refusal goes through the host's refusal path, so it is audited with its code
   and the provider never sees the call.

This is the rule SD-010 section 4 states: a tool that names a record by id is scoped by the record
it reads, checked again on every call.

### Binding to Tether (CONTRACT-033)

Tether asks `Policy.authorize(AuthzRequest(actor, action, resource, held, ...))`. For `call_tool`,
`resource` is the tool's name and the request carries no arguments. So:
- **Session-level checks run in the policy.** For every action, `batten.tether`'s policy checks
  that the actor is still entitled to each resource in `held` (for example the workspace a session
  is pinned to). An action that needs a held scope it lacks is refused.
- **Record-level checks run at `Host.invoke`.** The tool call reaches the operation with the
  session's held scope attached, and the operation's declared resource is checked there.

Tether accepts only its own reason codes. The binding maps batten reasons to them:

| Batten reason | Tether reason |
| --- | --- |
| `not_entitled`, `excluded`, `outside_scope` | `policy_denied` |
| `resource_required`, a missing held scope | `scope_required` |
| `entitlement_unavailable` | `policy_unavailable` |

The batten reason is kept in the host's audit frame and in the operation outcome the model sees
(`denied: not_entitled`, CONTRACT-032).

### Rules

1. Deny by default: no matching allow row means no access.
2. A deny row overrides any allow, at any level of the parent chain.
3. Entitlements narrow what roles allow. An operation still needs its role grant
   (`IdentityProvider.check`), and an application still needs its ledger grant.
4. Resolution reads the record; the caller's inputs never decide the parent or the scope.
5. Every refusal is audited with actor, action, kind, id and reason, never record contents.
6. **Row policy as the backstop.** The protected record's UMF row policy should agree with the
   decision, so a read that bypasses `Host.invoke` still sees only permitted rows.
   - UMF 0.10.18 row rules can say "related to a row the person may see" (`related`, `via`).
   - They **cannot negate**, so an exclusion (deny row) cannot be written as a native row rule.
   - Until UMF has a negating rule, the backstop is a batch-written access record (allow rows minus
     deny rows, recomputed when rows change), guarded by a `related` rule. This is open question 1.
7. **Operations deny by default on the Databricks host.** Today `DatabricksIdentities._granted`
   allows every operation when a deployment declares no grants
   (`packages/batten-local/src/batten/hosting/databricks/identity.py:431-436`). Under this contract
   an empty grant map allows nothing except the session snapshot.
   - An action whose authorization is a policy rather than roles remains "not narrowed by role"
     (`_deployment.py:369-391`). That is a different case, and entitlements may still narrow it.
   - The change of default is open question 2.

## Error Semantics

| Condition | Outcome code |
| --- | --- |
| No matching allow row, or the resource is unreadable or absent | `not_entitled` |
| A matching deny row | `excluded` |
| Resource outside the held scope | `outside_scope` |
| Declared resource input missing | `resource_required` |
| Resolve or row read failed | `entitlement_unavailable` |
| Unknown kind or action in a declaration or a row | admission `invalid_declaration` |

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
6. **Scope from data, on a test kind with a parent.** `item` in `workspace`:
   - a call holding scope `workspace:A` on an item whose record says workspace `B` refuses
     `outside_scope`, even when the inputs claim `A`;
   - after the allow row on `A` is removed, the next call refuses `not_entitled`.
7. **Tether binding.** A session whose held workspace loses its allow row is refused
   `policy_denied` at the next action, and the audit frame carries `not_entitled`.
8. **Agent tool.** An agent tool call on a record outside the session's held scope returns
   `denied: outside_scope` to the model.
9. **Empty grants.** A Databricks deployment with no grants refuses every operation except the
   snapshot.
10. **Backstop.** A direct table read through `TablePort` returns only rows the access record
    permits.

## Who needs it

- The approval desk: who may decide which requests, with a reviewer excluded from one request.
- A support desk: agents may read only the accounts of their team's workspace.
- A research workspace: members of a project may read its documents, and an agent session pinned
  to the project cannot read another project's documents.

## Open Questions

1. Should UMF gain a negating row rule (`not` or `except`), so that exclusions are enforced
   natively? Or is a batch-written access record acceptable as the row-level backstop?
2. Should operations deny by default on the Databricks host now, or only from a new deployment
   profile version? Deployments that rely on empty grants would stop working.
3. Should the entitlement rows live in each application's schema (this contract) or in the host's
   store schema (ADR-021), shared by every application on the host?

The next three questions record choices this draft makes on its own. They are still to be confirmed
against the `batten.tether` binding as it is built.

4. **Policy order.** This draft checks, in order: the ledger, the agent's roles, entitlements on
   `AuthzRequest.held`, the application's hook, then deny (CONTRACT-033). Is that the order the
   binding implements?
5. **Where the held scope travels.** This draft adds an optional host-only `held` field to
   `ExecutionScope`, rather than a new `OperationCall` attribute, so a caller cannot forge it. Does
   the tool call path attach it there?
6. **Reason mapping.** This draft maps `not_entitled`, `excluded` and `outside_scope` to Tether's
   `policy_denied`, `resource_required` and a missing held scope to `scope_required`, and
   `entitlement_unavailable` to `policy_unavailable`. It keeps the batten reason in audit and in
   the operation outcome. Should Tether instead accept application-registered reasons?