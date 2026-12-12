---
ddx:
  id: CONTRACT-017
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
  schemas:
    - id: batten.data.catalog.settings
      version: "0.1.0"
      title: Governed data requirement settings
      path: docs/helix/02-design/schemas/governed-data.schema.json
      schemaFormat: json-schema
---

# CONTRACT-017: Governed data

**Contract ID**: CONTRACT-017
**Type**: host capability, built in `batten.governed`
**Version**: 0.1.0; capability `batten.data.catalog/1`
**Related**: FR-26; the studio's `uxbs.catalog/unity`; CONTRACT-003/004

## Purpose

Let an application read or change organisation tables, such as Unity Catalog tables, as the signed-in person, so the platform's own grants decide what each person sees.

## Scope and Boundaries

Version 1 is table reads and, where declared, writes through the platform's SQL interface. A person may choose among warehouses the operator offers. The choice is kept for that person and does not grant access. Lineage, table creation, grants administration and bulk export are outside version 1. A service identity is never used for reads: a call without a person's credential is refused.

Built in `batten.governed`; see [the guide](../../guide/developer/governed-data.md). Differences from the first design: the host settings key is `governed_data` (its value holds `sources`); the client does not take a SQL statement. `Source.query(columns, where=, order_by=, limit=)` builds a parameterized `SELECT` over the declared table, and `insert`, `update` and `delete` build parameterized writes, so a statement cannot name an undeclared table by construction and `columns` is enforced, not only checked. Filters are equality joined by AND; `update` and `delete` refuse an empty filter.

## Normative Surface

`governed-data.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.data.catalog, version: '1'}`. `sources` is a list of `{id, table, access, columns?}`. `table` is a three-part name. `access` is `read` or `write`; `columns` limits what the application can select. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.data.catalog.source(context, id)` returns a `Source` without I/O. Context is host-authenticated invocation context; a client cannot supply an actor or a person.

`Source.query(columns, where=, order_by=, limit=)` runs a parameterized read of the declared table. `Source.insert(values)`, `Source.update(values, where=)` and `Source.delete(where=)` apply a declared write. There is no statement argument and no `apply`. Filters are equality joined by AND; `update` and `delete` refuse an empty filter.

`Catalog.choose_warehouse(warehouse)` stores that warehouse id for the signed-in person. Only that person's session can set it, and only when that session holds the person's token. That person's later statements use it. The choice grants nothing. A malformed warehouse id is `invalid_request`. An id that is not in the operator's current list is `warehouse_refused`.

`Catalog.warehouses()` returns the warehouse ids the operator offers and the signed-in person's stored choice. The stored id is included when it is no longer offered, and no statement is sent. It shows only that person's own choice, so it does not need the person's token. With one configured warehouse it returns that id and no choice. An executor without warehouses returns an empty offer and no choice.

### Rules

1. The statement runs as the calling person with that person's credential. Batten keeps no cached data or decision.
2. Only declared tables are reachable; a statement naming another table is refused before it is sent.
3. Reads state the platform and the time they were served, so staleness is visible.
4. `write` is never implied by `read`; a write needs its own declaration and the platform's own grant.
5. The operator offers one warehouse, or a list that includes that warehouse as the default. One configured `warehouse_id` uses that warehouse for every statement and refuses a choice, including when the stores binding lists `settings`. The host attaches the settings store only when more than one warehouse is offered. A deployment that does not keep the settings store does the same.
6. A choice is one row in the store family's `person_settings` table, keyed by the application, the person and the setting name `warehouse`. The value is the warehouse id. The row is not a grant. Another person's session cannot read or replace it.
7. A statement is sent only when the warehouse is in the operator's current list. No stored choice uses the default. An id that was never offered, or is no longer offered, sends nothing.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Source not declared | `unknown_source` | No |
| Person lacks the platform grant, or is not a person | `permission_denied` | No |
| Statement touches an undeclared table or column | `source_refused` | No |
| Platform unreachable, or the settings store cannot be read | `unavailable` | Yes |
| Malformed column, value, limit, declaration or warehouse id | `invalid_request` | No |
| Write to a `read` source | `source_refused` | No |
| No binding for declared sources | `capability_unavailable` | No |
| This host keeps one warehouse and does not store a choice | `capability_unavailable` | No |
| Warehouse is not in the operator's current list | `warehouse_refused` | No |

## Open Questions

1. Whether Arras or Weft is the provider for Unity Catalog, or a Databricks-specific module. Resolved for now: a small Databricks SQL executor (`batten.governed.databricks`).
2. Whether `columns` is enforced by Batten or only checked. Resolved: enforced; an undeclared column is `source_refused` before anything is sent.
