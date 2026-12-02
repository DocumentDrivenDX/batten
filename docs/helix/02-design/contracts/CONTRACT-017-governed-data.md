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
**Type**: host capability, design only
**Version**: 0.1.0; capability `batten.data.catalog/1`
**Related**: FR-26; the studio's `uxbs.catalog/unity`; CONTRACT-003/004

## Purpose

Let an application read or change organisation tables, such as Unity Catalog tables, as the signed-in person, so the platform's own grants decide what each person sees.

## Scope and Boundaries

Version 1 is table reads and, where declared, writes through the platform's SQL interface. Lineage, table creation, grants administration and bulk export are outside version 1. A service identity is never used for reads: a call without a person's credential is refused.

This is a first design. Names of client functions are proposed and nothing here is built.

## Normative Surface

`governed-data.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.data.catalog, version: '1'}`. `sources` is a list of `{id, table, access, columns?}`. `table` is a three-part name. `access` is `read` or `write`; `columns` limits what the application can select. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

### Client

`batten.data.catalog.source(context, id)` returns a `Source` without I/O. `Source.query(statement, params, *, limit)` runs a read statement; `Source.apply(change)` applies a declared write. Context is host-authenticated invocation context; a client cannot supply an actor.

### Rules

1. The statement runs as the calling person with that person's credential. Batten keeps no cached data or decision.
2. Only declared tables are reachable; a statement naming another table is refused before it is sent.
3. Reads state the platform and the time they were served, so staleness is visible.
4. `write` is never implied by `read`; a write needs its own declaration and the platform's own grant.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Source not declared | `unknown_source` | No |
| Person lacks the platform grant | `permission_denied` | No |
| Statement touches an undeclared table or column | `source_refused` | No |
| Platform unreachable | `unavailable` | Yes |

## Open Questions

1. Whether Arras or Weft is the provider for Unity Catalog, or a Databricks-specific module.
2. Whether `columns` is enforced by Batten or only checked.
