# Resource entitlements

`batten.entitlements` ships in `novirhyza-batten` and implements `batten.entitlements/1`
([CONTRACT-035](../../02-design/contracts/CONTRACT-035-resource-entitlements.md)). Roles say
which operations a person may call. Entitlements say on which records. Without a matching row
the answer is no.

## Declare it

```python
from batten.contracts import Operation, Resource
from batten.entitlements import parse_entitlements

settings = parse_entitlements({
    "kinds": [
        {"id": "workspace"},
        {"id": "item", "parent": "workspace", "resolve": "locate_item"},
    ],
    "actions": ["read", "change"],
})
operations = (
    Operation("locate_item", False),
    Operation("change_item", True, resource=Resource("item", "id", "change")),
)
```

`resolve` names a query. The host calls it as the caller with `{"id": ...}`, so the caller
needs a role that allows it. It answers from the record, never from the caller's inputs:

- `succeeded` with `id`, and `parent_id` when the kind has a parent (`null` for a record
  with none). Leaving `parent_id` out refuses the call, because an exclusion on the parent
  would be missed.
- `not_found` or `denied` when the caller cannot read it. Both become `not_entitled`.

An operation with a `resource` takes no GraphQL selection, because a selection names records
outside the inputs.

## The rows

The application keeps one record of rows, `entitlements` unless `grants` names another table:
`id`, `subject_kind` (`person` or `group`), `subject`, `action`, `resource_kind`,
`resource_id`, `effect` (`allow` or `deny`) and `expires_at`. `*` stands for every action or
every id. A `deny` row anywhere between the record and its top container wins.

The host reads the rows as the application's batch role, so the record's UMF policy must allow
`select` to `batch`, and should deny it to people.

A host that opens `HostedTables` itself passes `entitlements=True`. Its login must be allowed to
act as the batch role, and no install grants that: an operator runs `batten-databricks
tables-migrate BUNDLE DEPLOYMENT --login ROLE --grant-batch` once. Without it the tables do not
open. A local host needs no grant, and for a prepared release that declares
entitlements `--provision` gives it. A prepared release that adds them is a new release. When
an earlier release already installed the record and its policy, `batten-databricks readmit` pins it on
the same database and gives that right. When it did not, the tables have changed: provision a new
database for it. A host does not start on the old one.

A person row's `subject` is the person's permanent id, the string the host puts in
`call.person_id`: `workspace-user:<workspace user number>` on Databricks, `invited:<32 hex>` for a
person an invitation admits, and `local:<32 hex>` for a fixture person on the local host. It is never
the sign-in name. A row whose `subject` is not of that form, such as `user:<email>` or a bare login,
matches nobody, and a deny written that way would let its person in, so the host refuses every
call on the resource it names (`entitlement_unavailable`). The local host and a Databricks host serving UMF tables
with an `execution` also refuse to start while the record holds one; a prepared release and the
bundled-app runner refuse only at the call. Name people through `call.person_id` (the caller), the map of installed people that
`execution(tables, people)` receives (each native role's `InstalledPerson`, with `id` and `login`,
on an installation with a database role per person), or, on the local host, `runtime.person_id(login)`
after `open`. A local seed set cannot hold a person row, because no id exists yet; write it after
the host opens. A person who is not installed has no id an application can find, so an exclusion
for them cannot be written ahead of time.

Put check constraints on the columns with fixed values. A row that names an undeclared kind,
action or effect refuses every call it might apply to, because it may be an exclusion with a
misspelled name.

## Give it to a host

| Host | Settings | Resources | Groups |
| --- | --- | --- | --- |
| `LocalRuntime` | `LocalApplication(entitlements=...)` | `Operation(resource=...)` | `memberships` |
| A prepared release, with `batten run` | `entitlements` in `capabilities.json` | `resources` in `capabilities.json` | each fixture actor's `groups` |
| The same release on Databricks, standalone or embedded | the same | the same | the workspace's group ids, read with the person's token |

An application's own operations on Databricks have no `capabilities.json`. Preparation writes the
settings and each `Operation(resource=...)` into the bundle's manifest; see
"Run an application's own operations" in [hosting](hosting.md). Its groups are the workspace's too.

```json
{
  "entitlements": {"kinds": [{"id": "item", "resolve": "locate_item"}], "actions": ["change"]},
  "resources": {"change_item": {"kind": "item", "input": "id", "action": "change"}}
}
```

In a prepared release `locate_item` is an ordinary action of the worker that answers
`{"ok": true, "id": ..., "parent_id": ...}` with no effects, or the code `NOT_FOUND`. It becomes a
read, so it takes no key. A Databricks host needs token verification (`BATTEN_IDENTITY_VERIFICATION`)
for this, because the groups come with it. The approval desk is a worked example.

## What a caller sees

| Code | Status | Why |
| --- | --- | --- |
| `resource_required` | `invalid` | The input that holds the id is missing |
| `not_entitled` | `denied` | No row allows it, or the caller cannot read the record, or there is none |
| `excluded` | `denied` | A `deny` row matches |
| `entitlement_unavailable` | `unavailable` | The record, the rows or the person's groups could not be read |

The provider never sees a refused call. Every audit frame of a call on a resource carries
`resource_kind`, `resource_action` and `resource_id`. The `resolve` query is a call of its own
and is recorded as one.

## Ask the same question elsewhere

```python
decision = await host.entitlements.decide(actor, "change", "item", "i-1")
decision.allowed, decision.reason  # (False, "excluded")
decision.chain                     # (("item", "i-1"), ("workspace", "A"))
```

`host.entitlements` is `None` when the application declares none. The actor must already be
authenticated. `decide` never raises: a failure is `entitlement_unavailable`. Nothing is kept
between two decisions, so a changed row takes effect at the next call.

## In an agent session

`batten.tether` asks the same question for agents. An application can start a session about some
resources ([Run agents on Databricks](hosting.md#run-agents-on-databricks)). At every gate the
person must still be allowed `held_action` (`read` unless declared) on each of them; a running turn
may reuse an allowed answer for less than one second (below). A tool call on a record is refused as
`outside_scope` unless the record, or one of its parents, is one of those resources, and as above
when the person may not act on it. The model sees only `x.batten.denied`; the audit frame has the
reason.

A tool whose operation declares no `resource` is not compared with the session's resources: batten
cannot tell which record the call is about. It can therefore reach records outside them. Declare
`resource` on every operation that acts on a record, or refuse the call in the application's
`authorize` hook.

A running turn asks about each of the session's resources once a second at most, not at every
gate, and so do one `result()` call on the turn and the stream of a person who is following the
session. After a row is revoked, the turn may therefore go on, and the person may go on seeing it,
for up to one second. A tool call always asks again, so it is refused at once, and so are a new
turn, a new `result()` call and any other read. Your `authorize` hook is still asked at every gate.
