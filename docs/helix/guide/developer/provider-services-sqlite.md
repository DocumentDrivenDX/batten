<!-- provider: batten.services.sqlite -->
<!-- store: A SQLite file on one machine -->
<!-- evidence: Local tests -->
<!-- helix:publish audience=developer page=provider-services-sqlite kind=reference voice=onboarding budget=200 reviewed=2026-12-30/evaluator-providers-3/4b45a4351ff218ce -->
<!-- helix:source packages/batten/src/batten/services/sqlite.py sha256:e538bafedaefc1c1 -->
<!-- helix:source docs/helix/guide/developer/service-binding.md sha256:26949c1693c6f01c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-009-service-discovery-and-binding.md sha256:b5093c857dc272d5 -->

# batten.services.sqlite

`SqliteBindingStore` is the local store for `batten.services.binding/1`. One app uses a service another app exports, through a binding the host issued. Versions match exactly, and nothing falls back.

## Configuration

`SqliteBindingStore(path, timeout=30)` takes the database file. The operator builds a `Binder(catalog, qualified, store, deployment)`. `catalog` comes from `parse_catalog(records)`. `qualified` lists the profiles the host has qualified.

Without `may_bind`, every `Operator` call is `denied`.

## Minimal example

```python
from batten.services import Binder, Operator, parse_catalog
from batten.services.sqlite import SqliteBindingStore

qualified = {"table": frozenset({("table.read", "1")})}
binder = Binder(parse_catalog(records), qualified, SqliteBindingStore(path), "prod")
binding = await binder.issue("need@1", "resource-7", Operator("ops", may_bind=True))
await binder.activate(binding, Operator("ops", may_bind=True))
```

In the app, `services(context).use("customers")` rechecks the binding on each call.

## Local testing

Build a small catalog from fabricated records and bind it. `resolve` is read-only, so a test can check a refusal without any effect. This store is the stand-in for [batten.postgres.services](provider-postgres-services.md). Tests are in `tests/services`.

## Known limits

- It is for one machine.
- A store that cannot be read raises `store_unavailable`, even for an optional requirement. Nothing is cached.
- The catalog snapshot is supplied by the operator. Discovery through Arras is not built.
- A binding yields the transport, its pinned profile and an opaque resource. There are no transport accessors.
- There is no retirement check for active dependents and no drain or replacement flow.
- UMF semantic validation of contracts and descriptors is not built.
