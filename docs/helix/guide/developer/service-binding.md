# Service binding

Providers: [`batten.services.sqlite`](provider-services-sqlite.md), [`batten.postgres.services`](provider-postgres-services.md). This page is the guide to using the capability; each provider page is the reference for its constructor, settings and limits.

`batten.services` implements the portable half of
[CONTRACT-009](../../02-design/contracts/CONTRACT-009-service-discovery-and-binding.md): one app
uses a service another app exports, through a binding the host issued. Versions match exactly,
and nothing falls back.

## Catalog

A snapshot holds `applications`, `interfaces`, `exports` and `requirements` (camelCase, as in
`services.umf.json`). `parse_catalog` refuses malformed records (`declaration_invalid`), bad
digests or one ID with two contents (`artifact_invalid`) and an unknown transport
(`semantics_unchecked`). `verify_artifacts(catalog, bytes_by_id)` checks every original artifact
against its SHA-256. `resolve` also refuses dangling references.

## Resolve and bind (operator)

```python
from batten.services import Binder, Operator, parse_catalog
from batten.services.sqlite import SqliteBindingStore

qualified = {"table": frozenset({("table.read", "1")})}      # profiles the host has qualified
binder = Binder(parse_catalog(records), qualified, SqliteBindingStore(path), "prod")
found = binder.resolve("need@1", visible=can_see)             # read-only; evidence, no effect
binding = await binder.issue("need@1", "resource-7", Operator("ops", may_bind=True))
await binder.activate(binding, Operator("ops", may_bind=True))
```

`resolve` picks the one visible export that implements the requirement's exact interface
revision. None: `service_unavailable` if required, an inactive result if optional. Several
without a `selectedExport`: `service_ambiguous`. A selected export for another interface, or a
profile the host has not qualified: `service_incompatible`. A hidden export is the same as an
absent one. `startup_order` returns applications providers-first and raises `component_cycle`
for a required cycle.

`issue` records an immutable revision named by the requirement, the evidence digest and the resource (the same resolution bound to another resource is a new revision); a new
catalog, descriptor, deployment or contract gives a new revision that must be activated again.
Without `may_bind` every call is `denied`.

## Stores

`SqliteBindingStore` is for one machine. `batten.postgres.services.PostgresBindingStore(source,
scope)` is the shared, durable store of the PostgreSQL store family: revisions cannot be updated
or deleted by the runtime role, an activation must name a revision of the same requirement (a
composite key), and every activation and retirement is logged. A store that cannot be read
raises `store_unavailable` on both stores, even for an optional requirement; nothing is cached.

On the Databricks host list `services` in the stores binding's `components`, and give
`DatabricksBindings.services` a `ServicesBinding(catalog, deployment, admitted, grants)` where
`catalog = load_catalog(path, sha256, artifacts)` refuses a file whose SHA-256 differs from the
operator's pin. A new catalog is a new pin and a redeploy; bindings issued under the old one are
`binding_stale` until reissued. The host has no operator command yet: issue and activate with
`Binder` over a `PostgresBindingStore` in operator code.

## Use (the app)

```python
settings = {"service_binding": {"consumer": "queue@1"}}      # the app's revision in the catalog
# operator: HostCapabilities(..., services=ServicesBindingConfig(catalog, store, "prod",
#                                                                admitted, grants))
from batten.services import services

handle = await services(context).use("customers")           # None for an unbound optional one
handle.transport, handle.profile, handle.resource
```

Each `use` rechecks the binding against the current catalog (the evidence digest), the
deployment, whether the provider's application is still admitted, and the caller's grants.
Changed contract, descriptor, provider or deployment is `binding_stale`; a revoked grant is
`denied`, effective on the next call even for a cached binding; nothing is replayed. The
handle's `resource` is an opaque host reference for the transport's own capability. It grants
nothing by itself. Audit records `services:use:<requirement>` and its outcome.

## Not built

Discovery through Arras, transport accessors, retirement with dependents and drain, and UMF
validation of contracts and descriptors.
