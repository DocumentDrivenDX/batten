<!-- helix:publish audience=developer page=hosting kind=explanation voice=onboarding budget=500 reviewed=2026-12-30/evaluator-hosting-1/3112ee49e3ae586b -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-014-umf-vocabularies.md sha256:feca230e4c1703db -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md sha256:ee1218586757a09d -->
<!-- helix:source docs/helix/02-design/adr/ADR-008-independent-composition-axes.md sha256:55626555379d1780 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-001-public-host-api.md sha256:cd84f2ff8ed56efa -->
<!-- helix:source docs/helix/02-design/adr/ADR-004-public-async-host-api.md sha256:7e563f0b689d1140 -->
<!-- helix:source docs/helix/02-design/adr/ADR-006-typed-file-configuration.md sha256:d693d339350ec93e -->

<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-010-platform-assets.md sha256:b02cf079098d4ad1 -->
# Choose a host

A host profile binds the application to identity, resources, providers and lifecycle ownership. Changing that profile preserves the application's declared business meaning.

## Find the task you came for

Each page below covers one placement or one task.

| You want to | Read |
|---|---|
| Run a bundle on your machine, serve files, or set request limits | [Host a bundle locally](hosting-local.md) |
| Run the host as a Databricks App, run agents, or reach its MCP server | [Host on Databricks](hosting-databricks.md) |
| Decide who a person is and which groups may enter | [Identity on Databricks](hosting-identity.md) |
| Keep, prune or export the audit record | [Carry attribution and keep the audit record](hosting-audit.md) |
| Install UMF tables on Lakebase | [Relational data on Lakebase](hosting-lakebase.md) and [the shared person role](hosting-lakebase-shared-role.md) |
| Add people, upgrade or serve installed tables | [Operate installed UMF tables](hosting-lakebase-operate.md) |
| Run an application's own operations and jobs on Lakebase | [Run what the application owns on Lakebase](hosting-lakebase-own.md) |
| Pick a provider for a capability | [Providers](providers.md) |

## Run a standalone service

In the standalone pattern, Batten owns its service lifecycle inside operator-managed infrastructure. The operator supplies authenticated identity, approved providers and resources.

Batten does not provision that infrastructure. A platform choice such as Lakebase is separate from the hosting pattern.

## Embed in an existing host

An embedding application supplies services through Batten's public API. It can lend a database service and retain ownership of its lifetime.


## Share infrastructure across applications

Shared hosting targets hundreds of applications using common declarative services. Each application retains its own authorization, resource allocation, diagnostic attribution and lifecycle.

Hosts enforce configured concurrency, limits and fairness. Application shutdown preserves other borrowers' services. Actual fleet capacity requires workload and failure-domain measurements.

Required telemetry remains host-controlled. An application cannot disable required capture, and capture loss stays visible. Graph interactions check declared capabilities and current target access.

## Choose execution placement separately

The design distinguishes in-process execution, child processes and remote workers. Each selected provider must support its placement; a mismatch refuses instead of silently relocating work.

Remote workers require a separately qualified transport, authority and recovery profile. Configuration syntax alone does not supply those guarantees.

## Deploy assets before startup

Operators review and apply asset deployment plans separately from application startup. Trusted receipts identify outputs; preparation checks their contracts, current access and readiness.

A deployed pipeline definition may still need an explicitly authorized initialization run before its tables are usable. Start and reload never provision, migrate or grant access.

Deployment ownership differs from client lifetime. Stopping or removing an application preserves persistent assets by default. External assets retain their producer's lifecycle owner.

## Keep authority explicit

Profiles contain typed settings and opaque resource references. Trusted host services resolve identity and credentials. Application declarations cannot select another tenant or grant themselves provider access.

[Use the deployment schemas](deployment-schemas.md) to pin a host profile and set environment-specific bindings. [Read the host profile contract](https://github.com/DocumentDrivenDX/batten/blob/main/docs/helix/02-design/contracts/CONTRACT-004-host-profiles.md).

## Reference

Every public name of `batten.contracts` and `batten.runtime` is in the [API reference](api-reference.md). The PostgreSQL stores of a deployed host are in [PostgreSQL stores](postgres-services.md).

