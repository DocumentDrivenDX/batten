<!-- provider: batten.governed.databricks -->
<!-- store: A Databricks SQL warehouse, running statements as the signed-in person -->
<!-- evidence: Fake of the statement execution API in CI; ran in an App on the dev workspace for one person -->
<!-- helix:publish audience=developer page=provider-governed-databricks kind=reference voice=onboarding budget=350 reviewed=2026-12-30/evaluator-providers-1/781ff9da6b544b18 -->
<!-- helix:source packages/batten/src/batten/governed/databricks/__init__.py sha256:411e03d3d4a93673 -->
<!-- helix:source docs/helix/guide/developer/governed-data.md sha256:72e4c3199da4803c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-017-governed-data.md sha256:f012389f929d6f76 -->

# batten.governed.databricks

`DatabricksSql` is the Databricks provider of `batten.data.catalog/1`. It runs one parameterized statement per call on
a SQL warehouse, with the person's own token, so Unity Catalog grants decide what each person sees. Batten keeps no
cached rows and no cached decision.

## Configuration

`DatabricksSql(api_for, warehouse_id, parameter, wait_timeout='5s', *, offered=None, choices=None, timeout_seconds=25.0)`.
Batten imports no SDK; the host passes three things:

- `api_for(token)` returns `WorkspaceClient(token=token).statement_execution`.
- `parameter(name, value)` builds a `StatementParameterListItem`.
- `credentials.credential(actor)` returns that person's token, or `None` (`permission_denied`).

| Setting | Default | Meaning |
|---|---|---|
| `warehouse_id` | required | The one warehouse every person uses |
| `timeout_seconds` | 25 | Limit for one statement. Keep it below the host's own call limit (30 seconds by default) |
| `offered` | none | More than one warehouse id; the constructor's id must be in the list. Needs `settings` in the stores binding |

## Minimal example

```python
from batten.capabilities import GovernedBindingConfig, HostCapabilities
from batten.governed.databricks import DatabricksSql

executor = DatabricksSql(api_for, warehouse_id, parameter)
HostCapabilities(gate, capture, settings, governed=GovernedBindingConfig(executor, credentials))
```

The application declares `governed_data` sources and calls `source(context, "invoices").query(["id", "total"], where={"status": "open"})`.
See [Governed data](governed-data.md).

## Local testing

Use [batten.governed.sqlite](provider-governed-sqlite.md) for application tests. The executor itself is tested in
`tests/governed` against a fake of the statement execution API.

## Known limits

- A service or batch identity is refused: only a person's own credential is used. Batten does not obtain or refresh it.
- A slow statement is cancelled when the time is up or the caller leaves. A write then raises `GovernedError("uncertain")`
  unless Databricks says how it ended; read the table before you send it again.
- Ran against a serverless warehouse on the dev workspace (2026-12-09) and in an App as the signed-in person
  (2026-12-15). Two people with different grants have not used it at once, and a warehouse starting cold was not
  exercised.
- The grants report is `unknown` for every source.
- A person's warehouse choice is a row in `person_settings`, keyed by the forwarded subject, so a reassigned email keeps
  the previous person's choice. It was tested with fakes and native PostgreSQL 18, and has not run on a workspace.
