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
    - id: CONTRACT-027
      kind: informed_by
    - id: CONTRACT-029
      kind: informed_by
    - id: SD-047
      kind: informed_by
    - id: SD-048
      kind: informed_by
  schemas:
    - id: batten.data.catalog.settings
      version: "0.2.0"
      title: Governed data requirement settings
      path: docs/helix/02-design/schemas/governed-data.schema.json
      schemaFormat: json-schema
---

# CONTRACT-017: Governed data

**Contract ID**: CONTRACT-017
**Type**: host capability, built in `batten.governed`
**Version**: 0.2.0; capability `batten.data.catalog/1`
**Related**: FR-26; the studio's `uxbs.catalog/unity`; CONTRACT-003/004

## Purpose

Let an application read or change organisation tables, such as Unity Catalog tables, as the signed-in person, so the platform's own grants decide what each person sees.

## Scope and Boundaries

Version 1 is table reads and, where declared, writes through the platform's SQL interface. A person may choose among warehouses the operator offers. The choice is kept for that person and does not grant access. Lineage, table creation, grants administration and bulk export are outside version 1. A service identity is never used for reads: a call without a person's credential is refused.

Built in `batten.governed`; see [the guide](../../guide/developer/governed-data.md). Differences from the first design: the host settings key is `governed_data` (its value holds `sources`); the client does not take a SQL statement (a named statement is declared and reviewed, then run by id). `Source.query(columns, where=, order_by=, limit=)` builds a parameterized `SELECT` over the declared table, and `insert`, `update` and `delete` build parameterized writes, so a statement cannot name an undeclared table by construction and `columns` is enforced, not only checked. Filters are equality joined by AND; `update` and `delete` refuse an empty filter.

Version 0.2.0 adds named statements and a grants report, both built, and designs delegated person credentials, which are not built. The additions are optional, so the capability stays `batten.data.catalog/1` (CONTRACT-001: additive changes keep the major).

## Normative Surface

`governed-data.schema.json` owns the serialized settings shape.

### Declaration

Place the settings at `CapabilityRequirement.settings` with parent interface
`{id: batten.data.catalog, version: '1'}`. `sources` is a list of `{id, table, access, columns?}`. `table` is a three-part name. `access` is `read` or `write`; `columns` limits what the application can select. The host binds each declared item under
`binding.settings` through CONTRACT-004; the application never names a backend,
address or credential.

`statements` is an optional list of `{id, text, parameters?, limit?}`, the reviewed reads that one table cannot answer, such as joins and totals:

- `text` is one `SELECT`. It names a table only as `{source-id}`, a source from the same declaration, and a value only as `:parameter`.
- `parameters` maps each name to `string`, `integer`, `number` or `boolean`. The names must be exactly the ones the text uses.
- `limit` is the most rows returned, 1 to 1000, default 100.

### Client

`batten.data.catalog.source(context, id)` returns a `Source` without I/O. Context is host-authenticated invocation context; a client cannot supply an actor or a person.

`Source.query(columns, where=, order_by=, limit=)` runs a parameterized read of the declared table. `Source.insert(values)`, `Source.update(values, where=)` and `Source.delete(where=)` apply a declared write. There is no statement argument and no `apply`. Filters are equality joined by AND; `update` and `delete` refuse an empty filter.

`batten.data.catalog.statement(context, id)` returns a `Statement` without I/O. `Statement.run(values)` runs the declared text as the calling person with exactly the declared parameters. `Result.truncated` is true when there were more rows than `limit`.

`Catalog.grants()` reports, for the signed-in person, `none`, `read`, `write` or `unknown` for each declared source and statement, with the platform and the time it answered.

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

8. **What holds a statement to its sources.** Three separate things, and only the last is enforced by the platform:
   - *Batten's text check*, at admission. It refuses text that does not start with `SELECT`, has a second statement, a comment or a quoted identifier, or has `FROM` or `JOIN` followed by anything but a declared source or a subquery. It is not a SQL parser: it also refuses some valid text (`EXTRACT(YEAR FROM x)`, `WITH`), and it does not catch a table named after a comma.
   - *The approval.* With a ledger bound, each statement is the request `governed/statement/<id>` (CONTRACT-027), carrying the exact text, the tables behind its sources, the parameters and the limit. A change to any of them is a new request. A run also needs the grant of every source it reads.
   - *The person's own grants.* The statement runs with that person's credential, so a table the review missed still returns nothing the person could not read. The local SQLite catalog goes further and refuses any table outside the statement's sources.
9. A source's `columns` hold inside a statement: `{source-id}` becomes a subquery of only those columns. With a ledger bound, only the columns in the source's live grant count, read at each call:
   - A statement over a narrowed source sees only the granted columns. A query or write that names another one is `source_refused`, as is a query that names no columns.
   - A grant narrowed to no columns refuses the source. No columns means every column only when the declaration listed none.
   - A run uses the declaration held under the statement's id. A `Statement` built from anything else is refused.
10. The grants report repeats the platform and is never inferred from Batten's own settings, ledger or past calls. What the platform did not answer is `unknown`. A statement is `none` if any of its sources is `none`, else `unknown` if any is unknown, else `read`. The report is kept nowhere and grants nothing.
11. A statement has a time limit. When it passes, or the caller leaves, the host asks the platform to cancel the statement and then looks at how it ended.
   - A read is `unavailable`.
   - A write is `uncertain` unless the platform says that it succeeded or that it failed. This also holds when the host lost the platform's answer, and when the platform only says that the write was cancelled. It may have happened, so a caller looks at the table before repeating it. Batten never repeats a write.
   - A read result that comes in several parts is returned whole, up to the limit, or not at all.
12. Unity Catalog reporting waits for the Databricks slice. Until then `DatabricksSql` reports every source as `unknown`.

### Delegated person credentials (database roles and session renewal keys are designed, not built)

Rule 1 uses the signed-in person's own platform token. Additional uses need the person's identity:
a token for another service, which is built, and a database login of the person's own and a session
renewal key, which are not.

**The hold.** On a host that receives a person's forwarded token on each request (such as
Databricks Apps), the host holds that token for the request that brought it, for that person only,
and drops it when the request ends. A streamed response can be long, so the hold lasts until the
earliest of:
- the last part of the response being handed over, or the host seeing that the client has left. A background task that runs after the response does not have the token;
- 30 seconds before the token says it expires. The host reads the `exp` claim without verifying it, and only to shorten the hold;
- the operator's ceiling: `BATTEN_PERSON_TOKEN_SECONDS`, 900 by default and 3600 at most.

Work that outlives the request loses the token even when it started inside the request, with one exception. An **agent turn** (CONTRACT-033) runs after the request that starts, confirms or resumes it has been answered, so the turn gets a hold of its own on that request's token. It ends when the turn ends. Other work the request started still loses the token with the request. The token's expiry and the ceiling still count from the request, and at that moment the token is cleared. Only that turn, and work the turn starts, can read it: it stays in the turn's own context, never in the session or a table, and another request never lends to it. A batch actor never has one. The same hold serves governed data, files under the `person` authority, an ontology host and a `caller` model alias (CONTRACT-024).

**Session renewal key (accepted design, not built).** On a host that signs people in itself (such as
over OpenID Connect, where no platform proxy forwards a token on each request and identity or access
tokens last about an hour), the rule above that no token is kept in the session or a table changes
as accepted by the owner on 2026-12-25 (item 656: `"Yes, until they sign out or the session ends"`):
- The host may keep the credential that renews the person's sign-in **encrypted in PostgreSQL**,
  tied to that person's session, for as long as the session lasts.
- The host **deletes** that encrypted renewal key when the person signs out or the session ends
  (idle or absolute expiry, session replacement, eviction, or operator end of the person).
- **The encryption key is not in the database.** It is supplied separately through the host's
  configured secret source.
- The renewal key and any renewed or exchanged token belong to the host only. They are never
  exposed to the application, never logged or audited, and never shared across sessions or people.
  A batch actor never has one.

**Per-provider token isolation (accepted design, not built).** Each provider receives only a token
made for its own audience, never a token issued for another platform or provider. In particular, a
person's Databricks token is never passed to a non-Databricks governed-data provider (such as
BigQuery or Snowflake). See [SD-047](../solution-designs/SD-047-a-host-without-databricks.md) and
[SD-048](../solution-designs/SD-048-pluggable-providers.md).

**Scopes.** A Databricks App gets a person's token only for the scopes it declares. The host tells the signed-in person which scope each use needs and whether their token has it: `granted`, `missing`, or `unknown` when the token does not say. Databricks does not document the claim, so the report changes nothing: the platform still decides each call. A refusal there is `permission_denied`.

**On-behalf-of tokens for egress.** A connection (CONTRACT-029) may declare `auth: {person: {audience}}` in place of a secret reference. Every CONTRACT-029 rule still applies. In addition:
1. The host exchanges the held token for one bound to that audience and adds it to the request itself. The application never receives either token. The operator supplies the exchange for each audience (`PersonExchange`); Batten ships none. The audience `databricks-workspace` is the App's own workspace: it needs no exchange, and the held token goes to that workspace's host only.
2. The operator approves each pair of audience and host, as `egress/person/<audience>@<host>` in the ledger, risk `credential`. The token goes to that host only.
3. The exchanged token is never persisted, logged or audited. It is made for one request and never kept, and one that arrives after the hold has ended is dropped.
4. With no signed-in person, or no exchange for the audience, the request is refused `permission_denied` before anything is sent. It never falls back to a service identity or a secret. A host with no exchange at all refuses the release (`capability_unavailable`).
5. The call is recorded as `started` before the exchange, because the exchange may itself call another service. The exchange counts against the connection's `timeout_ms`.

**Per-person database roles.** The table hosts already give each person a PostgreSQL role: the host signs in as its own login and takes the person's role for each call. On Lakebase the person instead signs in as their own role, with a database credential issued for their identity, so PostgreSQL records the person and not the App.
1. Roles and their grants are created by the operator's provisioning step, never at startup.
2. A person without a role is refused. The host's login is never used in its place.
3. A pooled connection serves one person and is never reused for another.

## Error Semantics

| Condition | Error | Retry |
|-----------|-------|-------|
| Source not declared | `unknown_source` | No |
| Statement not declared | `unknown_statement` | No |
| Person lacks the platform grant, or is not a person | `permission_denied` | No |
| Statement touches an undeclared table or column | `source_refused` | No |
| Platform unreachable, or the settings store cannot be read | `unavailable` | Yes |
| A write whose ending is not known | `uncertain` | Look at the table first |
| A statement past its time limit (a read) | `unavailable` | Yes |
| Malformed column, value, limit, parameter, statement text, declaration or warehouse id | `invalid_request` | No |
| Write to a `read` source | `source_refused` | No |
| No binding for declared sources | `capability_unavailable` | No |
| This host keeps one warehouse and does not store a choice | `capability_unavailable` | No |
| Warehouse is not in the operator's current list | `warehouse_refused` | No |

## Open Questions

1. Whether Arras or Weft is the provider for Unity Catalog, or a Databricks-specific module. Resolved for now: a small Databricks SQL executor (`batten.governed.databricks`).
2. Whether `columns` is enforced by Batten or only checked. Resolved: enforced; an undeclared column is `source_refused` before anything is sent.
3. Which Unity Catalog interface answers the grants report for a person with that person's own token. Open: settle it in the Databricks slice, on a workspace.
