<!-- provider: batten.postgres.services -->
<!-- store: PostgreSQL tables with immutable revisions and an append-only activation log -->
<!-- evidence: Store tests ran on Lakebase (2026-12-09); the host has not served it on a workspace -->
<!-- helix:publish audience=developer page=provider-postgres-services kind=reference voice=onboarding budget=200 reviewed=2026-12-30/evaluator-providers-3/b7ef70936b71ac50 -->
<!-- helix:source packages/batten-local/src/batten/postgres/services.py sha256:26574b25146b8abc -->
<!-- helix:source docs/helix/guide/developer/service-binding.md sha256:26949c1693c6f01c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-009-service-discovery-and-binding.md sha256:b5093c857dc272d5 -->

# batten.postgres.services

`PostgresBindingStore(source, scope)` is the shared, durable store for `batten.services.binding/1`. The runtime role cannot update or delete revisions. An activation must name a revision of the same requirement, and every activation and retirement is logged.

## Configuration

On the Databricks host, list `services` in the stores binding's `components`. Give `DatabricksBindings.services` a `ServicesBinding(catalog, deployment, admitted, grants)`. Build the catalog with `load_catalog(path, sha256, artifacts)`, which refuses a file whose SHA-256 differs from the operator's pin.

A new catalog is a new pin and a redeploy. Bindings issued under the old catalog are `binding_stale` until reissued.

## Minimal example

```python
from batten.postgres.services import COMPONENT, PostgresBindingStore
from batten.services import Binder

await source.prepare([COMPONENT])
store = PostgresBindingStore(source, "my-app")
binder = Binder(catalog, qualified, store, "prod")
```

The host has no operator command yet. Issue and activate with `Binder` over this store in operator code.

## Local testing

Run against native PostgreSQL 18 (`tests/services`, `tests/stores`). [batten.services.sqlite](provider-services-sqlite.md) is the stand-in for application tests.

## Known limits

- The host admits the store with an operator-pinned catalog and has not served it on a workspace.
- Writes are idempotent by value, and any database failure, ambiguous commits included, is `store_unavailable`.
- Graph discovery through Arras is not built.
- Nothing checks that the platform resource release and deployment receipt an export uses are verified.
