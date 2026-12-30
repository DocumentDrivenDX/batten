# Governed data

Providers: [`batten.governed.sqlite`](provider-governed-sqlite.md), [`batten.governed.databricks`](provider-governed-databricks.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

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

A `Source` takes no SQL. Each call builds one parameterized statement over the declared
table, so a statement cannot reach an undeclared table, and values are bound, never
interpolated. Filters are equality joined by AND; `update` and `delete` refuse an empty
filter. A service or batch identity is refused (`permission_denied`): only a person's own
credential is used. Calls are audited as `governed:read:<source>` or `governed:write:<source>`
with the outcome, never rows or values.

## Named statements

A join or a total needs more than one table's filters. Declare the query, have it reviewed,
and run it by id:

```python
settings["governed_data"]["statements"] = [{
    "id": "open-by-region",
    "text": "SELECT c.region, SUM(i.total) AS total FROM {invoices} AS i "
            "JOIN {customers} AS c ON c.invoice = i.id "
            "WHERE i.total >= :least GROUP BY c.region",
    "parameters": {"least": "number"},
    "limit": 200,
}]

from batten.governed import statement

result = await statement(context, "open-by-region").run({"least": 100})
result.rows, result.truncated       # truncated: there were more rows than `limit`
```

Write each table as `{source-id}` and give it an alias, and write each value as `:name`. The
statement runs as the signed-in person. A source's `columns` still hold: the name stands for
only those columns.

The text must be one `SELECT` with no comments, quoted identifiers, backslashes or semicolons.
`FROM` and `JOIN` must be followed by `{source-id}` or a subquery, so `WITH` and
`EXTRACT(YEAR FROM x)` are refused; use a subquery and `year(x)`. This check finds mistakes. It
is not a SQL parser, and a table named after a comma passes it. What keeps a statement to its
tables is the approval of its exact text (`governed/statement/<id>` in the
[permission ledger](permission-requests.md); any change to the text is a new request) and the
person's own grants. The local catalog refuses any other table when the statement runs, so run
every statement against it in tests.

## Grants report

```python
report = await context.catalog().grants()
report.sources       # {"invoices": "write", "customers": "none"}
report.statements    # {"open-by-region": "none"}
```

Each value is `none`, `read`, `write` or `unknown`, as the platform answered for this person at
`report.served_at`. Use it to explain an empty page, not to decide access: the platform still
decides each call. The local catalog reports its own grants. The Databricks executor does not
report yet, so there every value is `unknown`.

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

### Slow statements on Databricks

`DatabricksSql(timeout_seconds=25)` limits one statement. Keep it below the host's own time limit
for a call (30 seconds by default). When the time is up, or the caller leaves, the statement is
cancelled.

A write then raises `GovernedError("uncertain")`, unless Databricks says how it ended. The same
happens when the answer to a write is lost. The change may have been made, so read the table
before you send it again. A read raises `unavailable` and can be repeated.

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

- The Databricks executor is tested against a fake of the statement execution API in CI. On
  2026-12-15 it ran in an App on the dev workspace as the signed-in person: a read, a write, and a
  named statement that Unity Catalog then refused, once the person had lost `SELECT` on one of its
  tables. Two people with different grants have not used it at once.
- A `Source` reads and writes by declared columns and equality filters. Joins and aggregates need
  a named statement.
- The local catalog is not Unity Catalog.
