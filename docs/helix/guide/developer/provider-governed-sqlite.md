<!-- provider: batten.governed.sqlite -->
<!-- store: A SQLite file with operator-written grants that imitate the platform's -->
<!-- evidence: Local tests only; it is a test stand-in, not Unity Catalog -->
<!-- helix:publish audience=developer page=provider-governed-sqlite kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-1/cb8210c9c26ae54d -->
<!-- helix:source packages/batten/src/batten/governed/sqlite.py sha256:7c672d6784989d01 -->
<!-- helix:source docs/helix/guide/developer/governed-data.md sha256:72e4c3199da4803c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-017-governed-data.md sha256:f012389f929d6f76 -->

# batten.governed.sqlite

`SqliteCatalog` is the local provider of `batten.data.catalog/1`. An application reads and changes organisation
tables as the signed-in person. Here a SQLite file holds the tables, and an operator-written grant map emulates what the platform would decide.

## Configuration

`SqliteCatalog(path, grants)` takes the database file and `grants`, a mapping from each credential to a mapping of
table to access level (`read` or `write`). `create_table(table, ddl_columns)` makes a table for tests. In the local
host, `LocalApplication.governed` carries the binding:
`GovernedBindingConfig(executor, credentials)`. `credentials.credential(actor)` returns that person's credential, or
`None`, which is `permission_denied`.

## Minimal example

```python
from batten.capabilities import GovernedBindingConfig
from batten.governed.sqlite import SqliteCatalog

catalog = SqliteCatalog(path, {"token-ana": {"main.sales.invoices": "write"}})
catalog.create_table("main.sales.invoices", "id TEXT, status TEXT, total INTEGER")
binding = GovernedBindingConfig(catalog, credentials)
```

The application declares sources in `governed_data` and calls `source(context, "invoices").query(...)`; see
[Governed data](governed-data.md).

## Local testing

This provider is the stand-in for [batten.governed.databricks](provider-governed-databricks.md). Run every named
statement against it in tests: the local catalog refuses any table the statement does not declare when the statement
runs. The tests are in `tests/governed`.

## Known limits

- It is not Unity Catalog. The grants are whatever you write in the map.
- The grants report (`context.catalog().grants()`) answers from the local catalog; the Databricks executor answers
  `unknown` for every source.
- Per-person database roles are designed in CONTRACT-017 and not built.
- Lineage, table creation, grants administration and bulk export are outside version 1.
