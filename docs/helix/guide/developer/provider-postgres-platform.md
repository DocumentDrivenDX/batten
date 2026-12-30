<!-- provider: batten.postgres.platform -->
<!-- store: PostgreSQL ledger tables with append-only requests and receipts -->
<!-- evidence: Store tests ran on Lakebase (2026-12-09); batten-databricks platform and this ledger have not run together on a workspace -->
<!-- helix:publish audience=developer page=provider-postgres-platform kind=reference voice=onboarding budget=250 reviewed=2026-12-30/evaluator-providers-2/14e8fd5dec5f2bfd -->
<!-- helix:source packages/batten-local/src/batten/postgres/platform.py sha256:707eb78343e59a09 -->
<!-- helix:source docs/helix/guide/developer/platform-assets.md sha256:7e630819266b2d79 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-010-platform-assets.md sha256:b02cf079098d4ad1 -->

# batten.postgres.platform

`PostgresLedger` is the Databricks deployment ledger for `batten.platform.assets/1`. It holds shared claims, append-only receipts and an ownership lease. The app only reads, and the deployer writes from a login of its own.

## Configuration

`PostgresLedger(source, scope, *, clock=None)`. On the Databricks host, list `platform` in the stores binding and give `DatabricksBindings.platform` a `PlatformOperator` with read access to the workspace. The host reads the newest receipt from the ledger. It cannot deploy, and it refuses to start until an apply has run.

The operator's commands need `BATTEN_PLATFORM_DATABASE_URL` and `BATTEN_PLATFORM_KEY` in the environment.

## Minimal example

```python
from batten.postgres.platform import COMPONENT, PostgresLedger

await source.prepare([COMPONENT])
ledger = PostgresLedger(source, "my-app")
```

The operator uses the ledger through `batten-databricks platform plan` and `platform apply`. See [batten.platform.databricks](provider-platform-databricks.md).

## Local testing

Run against native PostgreSQL 18 (`tests/stores`, `tests/platform_assets`). `claim` reports who inserted the row, so two operators with one request ID cannot both run effects. [batten.platform.local](provider-platform-local.md) with `SqliteLedger` is the stand-in for application tests.

## Known limits

- The lease serializes applies for one ownership scope in database time.
- A database failure is `capability_unavailable`.
- The Databricks bundle provider ran on the dev workspace with a SQLite ledger. The PostgreSQL ledger and the `batten-databricks platform` command have not run together there.
- Receipts carry an operator key shared by the deployer and the application.
