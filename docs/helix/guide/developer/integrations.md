<!-- helix:publish audience=developer page=integrations kind=explanation voice=onboarding budget=800 reviewed=2026-12-30/evaluator-guides/89b7b2823dc32b9c -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-009-service-discovery-and-binding.md sha256:b5093c857dc272d5 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-010-platform-assets.md sha256:b02cf079098d4ad1 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-007-messaging.md sha256:c7f9ad3eb46ae657 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-006-object-storage.md sha256:3cbba7b1dda2b976 -->
<!-- helix:source docs/helix/02-design/architecture.md sha256:eaee583588cda29e -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-005-ux-builder-binding.md sha256:0008fd4ad87e294d -->
<!-- helix:source docs/helix/02-design/adr/ADR-009-ux-builder-ownership.md sha256:69a1dd7a6bf94909 -->
<!-- helix:source docs/helix/01-frame/features/FEAT-009-composition-and-hosting.md sha256:ad49c3fcde9f276e -->
<!-- helix:source docs/helix/02-design/adr/ADR-002-native-umf-platform-dependency.md sha256:19b600b856750646 -->
<!-- helix:source docs/helix/02-design/adr/ADR-012-generic-platform-assets.md sha256:e37cd3a67b105565 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-100-storage-provider-host.md sha256:e2825ccf8e5b413e -->
<!-- helix:source docs/helix/02-design/adr/ADR-015-typescript-app-ui-delivery.md sha256:5e7b255d041b71c3 -->

# Upstream libraries and their boundaries

Batten connects platform capabilities through public boundaries. It depends on upstream libraries and preserves their meaning instead of carrying another implementation of their engines.

## Model and act with UMF

UMF supplies native models, typed access and action declarations. It also owns the saga semantics Batten intends to consume.

Batten binds saga references to explicitly qualified executors. It preserves original outcomes and uncertainty; it does not provide a fallback saga language or claim unsupported execution.

Weft owns query compilation. Arras owns ontology capabilities, and [batten.ontology.arras](provider-ontology-arras.md) adapts an Arras session to Batten's ontology capability. Their native types and semantics stay with their modules, outside the platform-neutral core.

## Deploy platform assets

Platform assets ship as `batten.platform`. An application declares the packages it owns and the external resources it needs. An operator reads a hash-bound plan, approves it, and applies it once per request, with signed receipts and recovery by observation. The application resolves opaque references and never holds deployment authority.

Two providers ship: [batten.platform.local](provider-platform-local.md) and [batten.platform.databricks](provider-platform-databricks.md). The bundle provider on Databricks owns bundle syntax, workspace bindings and Unity Catalog identities. It ran on the dev workspace with a SQLite ledger, though `batten-databricks platform` and the PostgreSQL ledger have not run together there. Read [platform assets](platform-assets.md).

## Store byte objects

A storage resource gives application hooks relative object keys and streamed byte operations. The host binds it to a local managed directory ([batten.storage.local](provider-storage-local.md)) or to a Unity Catalog volume ([batten.databricks.volumes](provider-databricks-volumes.md)).

The optional storage module owns the interface; each backend preserves its native authority. Application filenames and attachment metadata remain UMF records.

Write conditions can require an absent object or a matching version. Range reads can pin that version across requests. Multipart uploads check their captured condition when completing.

Listing is shallow by default, with child prefixes and key-only results. Richer summaries use native listing metadata without a separate request for every object.

Conditional updates, atomic visibility, integrity verification and resumability each require qualified support. An interrupted upload can leave an uncertain outcome; file bytes and metadata rows do not share a transaction.

A trusted host supplies identity, current permissions, feature grants, limits and outcome capture. Portable imports load no local or cloud backend.

The segment `.batten-assigned` is reserved for host-named objects. The host refuses an application key containing it as `denied` and omits it from listings.

Local verification covers conditional publication, pinned range reads, bounded listing, integrity and upload recovery on a managed POSIX namespace. The Databricks Files API 2.0 ran on a workspace and offers no conditional writes or multipart upload; its page lists what is proven.


## Publish and consume messages

Messaging ships as `batten.messaging` with declared queues and topics, idempotent publish, leased consumers, delayed retry and topic fan-out. Applications never receive a broker or database connection.

Stores are a single-machine SQLite file ([batten.messaging.sqlite](provider-messaging-sqlite.md)) and a PostgreSQL store ([batten.postgres.messaging](provider-postgres-messaging.md)). Every provider refuses `transactional_publish` and `stage`. Delivery retries keep their causal origin, and publication does not grant a consumer the producer's authority. Read [messaging](messaging.md).

## Discover shared application services

Service binding ships as `batten.services`. Records describe interfaces, exports, requirements and host-approved bindings. Resolution is exact, with no fallback, and use rechecks the catalog, provider and grants on every call.

Seeing an export grants no execution permission. The catalog is supplied by the operator today; discovery through Arras is not built. Read [service binding](service-binding.md), or the providers [batten.services.sqlite](provider-services-sqlite.md) and [batten.postgres.services](provider-postgres-services.md).

## Execute agents with Tether

Tether agent execution ships as `batten.tether`. It covers model calls through a declared alias, declared operations as tools, sessions with workflow states, policy composition and Tether's web API behind the host's gate.

Model access is separate and ships as `batten.model` ([batten.model.https](provider-model-https.md)). The application names an alias, and the host owns the vendor, model, key, budget and endpoint. Read [AI model](ai-model.md).

Agent tools still require declared bindings. An agent declared `manual` asks before every change, and a tool entry marked always-ask asks for itself. Otherwise an automatic-mode agent runs its tools without confirmation unless policy or the tool entry requires it. An unavailable API fails explicitly rather than switching endpoints.

## Design with ux-builder

The first reference apps use authored TypeScript interfaces through Batten’s public client and host context. A declarative UI compiler is a separate capability; those apps need real browser tests for their UI journeys.

ux-builder owns its design workflow, blueprint, components, themes and audits. Batten adds stable references between controls, UMF metadata and admitted operations.

A portable client and supplied host context connect the same screen across local, standalone and embedded hosts. Navigation, focus, confirmation and downloads follow that public boundary.

The UI must explain loading, denial, validation failure, success and uncertain outcomes. An uncertain write is observed through its original invocation identity; it must not become a fresh automatic write.

## Keep optional integrations optional

Headless applications omit UI dependencies. Platform modules are independently installed, and the host selects providers from a reviewed cohort.

Exact public API and package combinations require integration evidence. Upstream UI audit, browser authorization checks and native execution qualify different properties.

[Explore ux-builder](https://documentdrivendx.github.io/ux-builder/) or read the [binding contract](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/contracts/CONTRACT-005-ux-builder-binding.md).
