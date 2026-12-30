<!-- helix:publish audience=developer page=index kind=explanation voice=onboarding budget=800 reviewed=2026-12-30/evaluator-guides/4c70c69c2760139f -->
<!-- helix:source docs/helix/00-discover/product-vision.md sha256:0f44950139024471 -->
<!-- helix:source docs/helix/01-frame/prd.md sha256:e50a20aa72953aa2 -->
<!-- helix:source docs/helix/02-design/architecture.md sha256:eaee583588cda29e -->
<!-- helix:source docs/helix/02-design/contracts/CONTRACT-012-local-operation-host.md sha256:8a9af757bcd6aa05 -->

# Batten

Batten is an application SDK and packaged runtime in the Novirhyza family. Its goal is to reduce the cost and risk of operating hundreds of integrated AI applications on shared infrastructure.

## What ships today

The local runtime preview runs an approval desk and a visual application registry on PostgreSQL 18, with native UMF and Weft persistence. Every shipped capability has at least one provider: [Providers](providers.md) lists each provider with its configuration, local stand-in and known limits, and [Services](services.md) lists each capability and its gaps.

Local identities are development stubs. Several providers have not run against a real workspace, and the complete fleet remains a design goal. The interactive explorer on the home page illustrates the contracts and makes no service calls.

[Get started](example-approval-desk.md) with the approval desk, [compose an application](composition.md), [choose a host](hosting.md), or read the [architecture](architecture.md).

## Declare the application

Describe data and behavior through UMF, the platform's portable modeling foundation. Use typed Python hooks for application-specific work; TypeScript is for browser controls. Bind an interface to the same governed operations.

The host supplies identity, permissions, resource bindings and lifecycle. Authors choose capabilities without rebuilding that integration for every application.

## A complete runtime is a design goal

The design calls for a qualified set of runtime dependencies and deep declarative services. Application authors use the supplied APIs without running pip or npm installation.

Platform owners qualify dependency upgrades against affected application assertions, behavioral test coverage and required telemetry. Changed application or runtime inputs require fresh evidence.

## Shared services with explicit boundaries are a design goal

The design targets hundreds of applications sharing infrastructure, with per-application identity, limits, attribution and lifecycle control. Actual capacity requires measured workloads and service budgets.

Applications integrate through declared graph API capabilities and future defined interfaces. Each interaction checks current authority and target access; a graph relationship grants no permission.

## Follow each decision

The default command/query model separates business changes from reads. Every system interaction retains its initiating user, delegation and effective execution identity where available.

OpenTelemetry instrumentation follows database, messaging, model and other service calls. Durable audit survives trace sampling, and unsupported native attribution remains explicit.

## Install only the modules you use

A small portable core handles admission, authorization, dispatch and dependency lifecycle. Separately installed modules connect tables, ontology, agents, models and other platform services.

UMF owns model, action and saga semantics. Weft supplies query compilation. Arras supplies ontology capabilities, and Tether supplies agent execution. ux-builder supplies UI design artifacts and tooling.

## Keep the application portable

Application requirements, hosting environments and execution placement are independent choices. The design allows local and embedded hosts to bind the same application artifact to different resources.

A provider must satisfy the required interface and exact compatibility checks. A missing capability produces a clear refusal before execution.


## Generated tests are a design goal

Authors declare desired behavior and refine it for the application. Batten must expose every fully declarative construct through the CLI and automatically generate property-based end-to-end tests.

That includes complete UI journeys and declarative hook outcomes. Generated sequences check declared invariants through the actual client, host and providers. Missing semantics or required coverage blocks qualification.

The same properties must qualify a candidate platform before migration. Results retain exact inputs, replayable failures and exploration bounds. Arbitrary procedural hooks need explicit semantic test contracts.

## Follow an example

[Run and walk through the approval desk](example-approval-desk.md), the example app in this release.
