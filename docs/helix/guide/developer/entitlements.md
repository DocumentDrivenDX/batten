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

Put check constraints on the columns with fixed values. A row that names an undeclared kind,
action or effect refuses every call it might apply to, because it may be an exclusion with a
misspelled name.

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
