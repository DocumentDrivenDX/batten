# Governed data

`batten.governed` implements `batten.data.catalog/1`
([CONTRACT-017](../../02-design/contracts/CONTRACT-017-governed-data.md)): an application
reads or changes organisation tables as the signed-in person, so the platform's own grants
decide what each person sees. Batten keeps no cached rows and no cached decision.

## Declare

```python
settings = {"governed_data": {"sources": [
    {"id": "invoices", "table": "main.sales.invoices", "access": "write",
     "columns": ["id", "status", "total"]},
    {"id": "customers", "table": "main.sales.customers", "access": "read"},
]}}
```

`table` is `catalog.schema.table`. `write` is never implied by `read`. When `columns` is
given, only those columns can be selected, filtered, ordered or written.

## Use

```python
from batten.governed import source

invoices = source(context, "invoices")            # no I/O
result = await invoices.query(["id", "total"], where={"status": "open"},
                              order_by=["-id"], limit=50)
result.platform, result.served_at                  # where and when the rows came from
await invoices.insert({"id": "inv-9", "status": "open", "total": 12})
await invoices.update({"status": "paid"}, where={"id": "inv-9"})
await invoices.delete(where={"id": "inv-9"})
```

There is no free-form SQL. Each call builds one parameterized statement over the declared
table, so a statement cannot reach an undeclared table, and values are bound, never
interpolated. Filters are equality joined by AND; `update` and `delete` refuse an empty
filter. A service or batch identity is refused (`permission_denied`): only a person's own
credential is used. Calls are audited as `governed:read:<source>` or `governed:write:<source>`
with the outcome, never rows or values.

## Bind (host)

```python
from batten.capabilities import GovernedBindingConfig, HostCapabilities
from batten.governed.databricks import DatabricksSql

executor = DatabricksSql(api_for, warehouse_id, parameter)   # no SDK import in Batten
HostCapabilities(gate, capture, settings,
                 governed=GovernedBindingConfig(executor, credentials))
```

`credentials.credential(actor)` returns that person's token on the platform, or `None`
(`permission_denied`). `api_for(token)` returns
`WorkspaceClient(token=token).statement_execution`, and `parameter(name, value)` builds a
`StatementParameterListItem`. `batten.governed.sqlite.SqliteCatalog(path, grants)` is a local
stand-in whose operator-written grants emulate the platform's; `LocalApplication.governed`
carries the binding in the local host.

## Warehouses

`DatabricksSql(api_for, warehouse_id, parameter)` uses that one warehouse for every person.
A choice is refused (`capability_unavailable`): this host keeps one warehouse and does not
store a choice. Statements still run as the person, with that person's token. Listing
`settings` does not change this. The host attaches the settings store only when more than
one warehouse is offered, so a settings outage or an old row cannot block a one-warehouse app.

To offer more, pass `offered=(warehouse_id, ...)` — the constructor's id is the default and
must be in the list — and list `settings` in the stores binding
([PostgreSQL stores](postgres-services.md)). After `batten-databricks stores-migrate`, the
host keeps each person's choice in `person_settings`. The person calls
`await context.catalog().choose_warehouse(warehouse_id)`. Only that session can set it, and
the call needs that person's token. No row means the default.
`await context.catalog().warehouses()` returns the offered ids and the stored choice,
including an id that is no longer offered, and sends no SQL. An id that is not in the
current list is `warehouse_refused` and sends no SQL. A malformed id is `invalid_request`.
The choice does not change the person's token, and the platform's grants still decide each
query.

The row is keyed by the forwarded subject `user:<email>`. A reassigned email keeps the
previous person's choice. This build does not separate them.

A deployment with no stores binding, or a stores binding that does not list `settings`,
keeps the single warehouse. Offering more than one warehouse without `settings` is refused
when the host starts.

## Limits

- The Databricks executor is tested against a fake of the statement execution API, not a
  workspace. The host must obtain and refresh each person's token.
- Reads and writes only by declared columns and equality filters; no joins or aggregates.
- The local catalog is not Unity Catalog.
