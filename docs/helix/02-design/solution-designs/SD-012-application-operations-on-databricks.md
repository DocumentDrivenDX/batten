---
ddx:
  id: SD-012
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-033
      kind: informed_by
    - id: CONTRACT-035
      kind: informed_by
    - id: ADR-018
      kind: informed_by
---

# SD-012: An application's own operations on the Databricks host

**Status**: Built, 2026-12-16. Slices 1 and 2 (jobs, 2.3) are merged (#130, #132, #133) on top of
PRs #111 (resource entitlements), #114 (batch tables) and #119 (UMF tables served by both Databricks
hosts), and slice 3, `query` (2.4), in #131. All are tested on local PostgreSQL 18 only; no workspace
run is recorded. A job process can open no session as a person,
and the execution's table port refuses every call in it, so a job function reads and writes only in a
hook. When the execution raises for an operation it does not know, a read is `unavailable` and a
change is `uncertain`, as for any provider that raises.

## 1. Problem

The local host takes an application's operations and the code that runs them:
`LocalApplication.operations` and `LocalApplication.execution`. Both Databricks hosts take
neither. They build the operation list from the release alone: a prepared worker's actions, or,
with #119, the table commands of a table-only bundle.

An application whose operations are Python code over the table port therefore cannot be deployed:

- a hook or a grant for one of its operations is refused, because the release does not declare it;
- an operation that shares a name with a table command is replaced by that command, so a browser
  would reach the table without the application's checks;
- a job is refused on a release that serves UMF tables;
- the agent's `authorize` and `attributes` functions cannot read a record as the session's person.

## 2. Design

One rule: the release declares, the operator's code supplies, and the two must agree. This is the
shape the local host already has.

### 2.1 The release names the operations

`manifest.json` of a `batten.bundle/1` bundle gains an optional member:

```text
operations: [
  {id, mutation, roles, timeout_seconds?, attributes?, resource?, job?}
]
```

| Field | Meaning |
| --- | --- |
| `id`, `mutation`, `timeout_seconds`, `attributes` | The fields of `batten.contracts.Operation`, with the same rules |
| `roles` | Required. The roles that may call it, with the meaning `roles` has on a UMF action. An empty list allows nobody |
| `resource` | Optional `{kind, input, action}` of CONTRACT-035 |
| `job` | Optional, default false. True when the batch actor may run it as a job function (2.3) |

The bundle is pinned by digest, so an operator cannot add an operation or widen a role. The
preparation script writes the member from the same `tuple[Operation, ...]` the application gives
the local host, plus one application-owned map from operation to roles. It names every operation
that nobody may call.

The manifest also gains an optional `entitlements` member: the `batten.entitlements` settings
of CONTRACT-035 (kinds with parent and `resolve`, actions, `grants`, `held_action`). A bundle
holds only the manifest and the model, so there is no other pinned place for them. It needs
`operations`, because `resolve` is one of them. The host reads the entitlement rows through
`HostedTables` as the application's batch actor, since such a release has no worker.

When `operations` is present:

1. The host's operation list is exactly this list. Hooks, grants, capability settings, agents and
   jobs are checked against it.
2. **Table commands are not operations.** `/operations/<table command>` is refused like any name
   the release does not declare, and so is a table command through GraphQL or an agent tool. An
   operation may share a name with a table command; the operation wins because the command is not
   in that namespace.
3. `authorization` (#119) must be absent. A bundle that has both is refused. A bundle with
   neither serves nothing.

When `operations` is absent, nothing changes: #119's table commands and `authorization`.

### 2.2 The operator's code supplies the execution

`DatabricksBindings` gains one member, with the type `LocalApplication.execution` has:

```text
execution: Callable[[TablePort, Mapping[str, str]], Execution] | None = None
```

- It is required when the bundle declares `operations` and refused when it does not. Either
  mismatch stops the host at start, with the reason.
- The host calls it once at start, with the same two arguments the local host passes. The table
  port is the person-only one of #114 over `HostedTables`: every table call runs as the person who
  made the request, under UMF's row rules, inside the host's connection limit.
- The second argument has the meaning it has on the local host: it maps each native database
  identity to a person's subject, so the execution can turn the owner stored in a row into a
  person. It covers everyone on the roster, and a job process receives the same map.
- `AgentOperator` and `serving_alias` are exported from `batten.hosting.databricks.embedded`, with
  `DatabricksBindings`, so an application imports no private module.
- Each call goes through `Host.invoke` as today: identity, the role grant from the manifest,
  CONTRACT-035 when the operation declares `resource`, the audit record before the effect, then the
  execution. The execution never sees a call the host refused.
- An operation the manifest declares and the execution does not know fails that call: a read as
  `unavailable`, a change as `uncertain`, because the host cannot tell whether anything was
  written. The host cannot list what code implements, so preparation and a start-up probe are not
  attempted.
- Behind the execution, table commands are limited by UMF's row rules and not by role. The
  operation's roles decide who reaches the execution.
- A person on the roster whom the table installation does not know is missing from the identity
  map and gets `unavailable` on table calls. The roster and the installation's people must agree.
- These hosts serve no GraphQL, so the refusal of a table command applies to the API and to agent
  tools.
- The embedded and the standalone host share this path. The standalone command line takes no
  bindings, so in practice an application with its own operations is embedded.

### 2.3 Jobs on such a release

#119 refuses jobs on a release that serves UMF tables, because a table-only bundle gives the batch
actor nothing it may do. With `operations` it has:

- A job function must be a declared operation with `job: true`. Any other is refused at load, by
  name.
- It runs as the application's batch actor through the same execution. The batch actor's table
  access is #114's: only the commands listed in `batch_tables`, through a hook.
- The batch actor must hold one of the operation's `roles`, as any actor must. `job: true` adds a
  condition and removes none.
- A read listed in `batch_tables` stays available to people through the execution, each under
  their own row rules. A listed write stays refused to every person. This changes #114, which
  refuses both; a page and a scheduled run may then share one read command.
- The job process binds the jobs capability when the release declares it, so a job function may
  start another declared job function.
- An application with hooks starts the run from its own entry point with its bindings, `execution`
  included (the embedded job entry, in work). Everything the stock job command enforces still
  holds.
- No job acts for a person (ADR-018).

### 2.4 `authorize` and `attributes` can read as the session's person

Facts already can: `FactContext.query` runs a declared operation that does not change data, as the
session's actor. `AgentRequest` and `AgentCall` gain the same `query` method, backed by the same
reader.

- It refuses an operation that changes data.
- It runs as the person of the session, never as the application, and each query is recorded.
- It is available on every request the runtime builds, so the functions can be written before the
  host exists and need no web request.
- It needs neither a live request nor the person's token, because a table read as the person
  uses the application's login. So it still works when a frame is described after the request has
  ended. If the person is no longer admitted then, the query is refused and the frame is written
  with its attributes omitted.
- The existing time limits for the two functions include their queries.

## 3. Refusals

| Case | Where | Result |
| --- | --- | --- |
| `operations` and `authorization` both present | Preparation and start | Refused |
| `operations` without `execution`, or the reverse | Start | Refused |
| A hook, grant, agent tool or job names an operation not in the list | Start | Refused, by name |
| A table command called by name | Request | The refusal for an undeclared operation |
| A person without one of the operation's roles | Request | `denied` |
| A job function without `job: true` | Job load | Refused, by name |
| `query` on an operation that changes data | Agent gate | Refused; the function's caller treats it as a denial |

## 4. Slices

One PR each, tested on local PostgreSQL 18 with fabricated data, through the embedded and the
standalone host.

| # | Slice | Tests |
| --- | --- | --- |
| 1 | 2.1 and 2.2 | An operation runs for a person with the role and is denied without it. An operation that shares a table command's name runs the application's code. The raw command is refused by name over the API and as an agent tool. A hook and a grant on a declared operation are admitted. Each mismatch in section 3 stops the start |
| 2 | 2.3, after slice 1, #114 and the embedded job entry | A declared job function runs as the batch actor and writes through `batch_tables`. One without `job: true`, a person's token and a wrong principal are refused |
| 3 | 2.4, beside slice 1 | `authorize` and `attributes` read a record as the session's person. A person who cannot read it gets no row. A mutating operation is refused |

## 5. Not in this design

- A prepared worker and an application's own operations in one release.
- A table client for hooks that acts as the person. The consumer does not need it: its hooks
  and its execution come from one factory and share the table port the execution received.
- Asking, from a job, whether another person is still admitted. It is a separate proposal and
  waits for the owner.
- A way for the host to prove that the execution implements every declared operation.
