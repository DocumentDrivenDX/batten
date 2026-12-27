---
ddx:
  id: SD-048
  type: solution-design
  activity: design
  authoring:
    home: repo
  links:
    - id: batten.prd
      kind: derived_from
    - id: ADR-001
      kind: informed_by
    - id: ADR-008
      kind: informed_by
    - id: ADR-023
      kind: informed_by
    - id: ADR-024
      kind: informed_by
    - id: ADR-025
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
    - id: CONTRACT-003
      kind: informed_by
    - id: CONTRACT-004
      kind: informed_by
    - id: CONTRACT-017
      kind: informed_by
    - id: CONTRACT-024
      kind: informed_by
    - id: SD-043
      kind: informed_by
    - id: SD-047
      kind: informed_by
---

# SD-048: Pluggable providers

**Status**: Accepted direction by the owner on 2026-12-25 (item 656: `"Yes, build it in this order"`).
Nothing described here is built. [SD-043](SD-043-the-host-binds-an-applications-model-and-secrets.md)
is accepted for `model` and `secrets` on the Databricks host. [CONTRACT-001](../contracts/CONTRACT-001-public-host-api.md),
[CONTRACT-003](../contracts/CONTRACT-003-composition.md), and
[CONTRACT-004](../contracts/CONTRACT-004-host-profiles.md) remain proposed.

Basis: section 6 of `batten-outside-databricks.md` (fourth version, 2026-12-25) and
`provider-seams.md` (read-only inspection of `origin/main` at `a45f4eb8`; no test was run).

## 1. The question and the owner's answers

Erik, item 656 (2026-12-25):

- AI Gateway: `"No, if we're exposing a gateway it should be a real one. Again, there are open source ones, and the cloud providers have them. One easy one would be openrouter. Perhaps we need to better encapsulate these provider interfaces and make them pluggable?"`
- May Batten be built this way: `"Yes, build it in this order"`.

Erik on Cayce (2026-12-25):

> "If the calling code knows it's using the in-memory backend, we have failed."

This record specifies the provider contract rules for [SD-047](SD-047-a-host-without-databricks.md)
(the host without Databricks).

## 2. What exists today

From `provider-seams.md` (`origin/main` at `a45f4eb8`):

- **Ports exist; the plug does not.** Nearly every capability has a small Python `Protocol` with
  no vendor types in it. What is missing is the selection mechanism: on the Databricks host,
  approved settings name a provider for only three needs (app tables, jobs, stores). Everything else
  is chosen in application code (`DatabricksBindings`) or fixed in the host.
- **SD-043 is the first accepted step.** [SD-043](SD-043-the-host-binds-an-applications-model-and-secrets.md)
  moves `model` and `secrets` into the approved host document and resolves bindings by requirement
  rather than by position, but leaves egress, ontology, governed data, storage, graph and messaging
  providers in `DatabricksBindings`.
- **Five inconsistent optional-feature patterns exist.** Only object storage's declared
  `ProviderProfile` can be checked before start. The others rely on host-set feature sets,
  `isinstance` checks at call time, silent `getattr` checks, or concrete class checks (`TetherBackend`).
- **Missing needs stop at the first failure.** Most `capability_unavailable` errors omit the
  missing need's name, and `required: false` is refused at admission.
- **Key safety and neutrality gaps:**
  - *Governed data* forwards the person's Databricks token to every bound `Executor`, puts
    Databricks warehouse choice in the portable client and error codes, checks table names against
    three `[A-Za-z0-9_]+` parts (blocking BigQuery project hyphens), writes `:name` parameters with
    no declared SQL dialect, and has no common conformance suite.
  - *Model and agents*: `ChatCompletionsBackend` collapses every non-2xx response (including 402,
    403, 422, 429) into retryable `unavailable`; `Request` lacks host-set person and application
    attribution; agents require `caller` identity and `TetherBackend`.
  - *Identity*: portable contracts know only `workspace-user:`, `invited:`, and `local:`, with no
    neutral kind for an OpenID Connect sign-in.
  - *Conformance suites*: most suites live under `tests/` and are not shipped; governed data,
    model, jobs `Backend`, secrets, notification backends, ontology, and platform assets have no
    shared suite across implementations. Only the browser conformance suite ships.

## 3. Six rules for pluggable providers

From section 6 of the accepted design:

1. **Each provider describes itself:** which interface (with major versions), which optional
   functions, which settings and secrets, which addresses it calls, and whose rights it uses (the
   application's or the person's).
2. **The approved settings of the host name one provider for each need.** The application says what
   it needs, never who provides it. This is what [SD-043](SD-043-the-host-binds-an-applications-model-and-secrets.md)
   decided for models and secrets, now for all needs.
3. **One place builds them** from an explicit list and reports everything that is missing or wrong
   at once, before the start. Nothing is found and loaded by itself
   ([ADR-008](../adr/ADR-008-independent-composition-axes.md)).
4. **One set of tests for each interface,** shipped with Batten. Every provider has to pass it.
   Tables of a company, models, secrets and jobs have none today.
5. **The code that calls does not know which provider it has.** If it needs to know whether an
   optional function is there, it asks for the function and not for the provider. (Erik on Cayce:
   `"If the calling code knows it's using the in-memory backend, we have failed."`)
6. **Which packages.** In the first version providers come from Batten and are in its pinned
   package list. Providers of others need a decision about that list
   ([ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md)) and wait for it.

## 4. Order of cleaning

From section 6 of the accepted design (detailed in `provider-seams.md` section 8):

1. **The common frame.** Provider descriptor, explicit host builder returning all findings at once,
   optional-function checks before start (replacing `isinstance`, `getattr`, and concrete-class
   checks), built as the generic form of SD-043's bindings rather than a second mechanism.
2. **Tokens for each provider.** Credentials scoped per audience (reusing the `PersonTokens` /
   `PersonExchange` shape from egress), so a provider receives only a token made for it and never
   another platform's token ([CONTRACT-017](../contracts/CONTRACT-017-governed-data.md)); neutral
   person kind for OpenID Connect.
3. **Secrets.** Neutral provider ids; `directory:` is already decided in SD-043.
4. **Models and agents.** Typed refusal errors, both `Backend` and Tether's `ModelPort` declared by
   one provider, host-set attribution, agents calling as the application on hosts whose approved
   settings allow it, and a shipped conformance suite.
5. **Governed tables.** Remove warehouse choice from the portable port (making it a provider
   setting), provider-checked table names, parameter markers and SQL dialect, `grants` as a
   declared feature, and a shared conformance suite over SQLite and Databricks before adding
   BigQuery or Snowflake.
6. **Files.** Ship the existing conformance suite, register providers, add S3-compatible storage.
7. **Jobs.** Declared scheduler limits, PostgreSQL `Store` and worker for a host without Databricks,
   and a conformance suite for `Backend`.

The parts that run on PostgreSQL everywhere (graph, notifications, messages, realtime, services,
permissions, and vector where the database has `pgvector`) stay available (`Same` in
[SD-047](SD-047-a-host-without-databricks.md) section 3) and only need their registry entry; graph
also moves out of `DatabricksBindings` into approved host settings (vector is declared unavailable
by name if `pgvector` is not installed). Ontology (Arras) stays available (`Same`) when an external
Arras deployment is configured and reachable without requiring a person's Databricks sign-in, and
is declared unavailable by name only when no such external Arras provider is configured or its
gateway requires Databricks sign-in. Platform assets (Databricks bundles) are declared unavailable
by name on a host without Databricks (`needs_databricks`) and stay available as an operator tool on
a connected host. Browser and executables (own programs) are declared unavailable by name until
qualified for the target host system (and, for executables, where the target system provides the
required isolation).

The interface-cleaning order above complements the product delivery order in
[SD-047](SD-047-a-host-without-databricks.md) section 7: app tables already have a named provider in
the host document, so they need little interface cleaning before step 1.

## 5. Relationship to existing records

- **[ADR-001](../adr/ADR-001-platform-modules-and-neutral-core.md) and [ADR-008](../adr/ADR-008-independent-composition-axes.md):**
  concrete services are wired at the host's composition root from an explicit registry; no plugin
  discovery; no vendor request types crossing core ports.
- **[ADR-023](../adr/ADR-023-host-module-locks.md), [ADR-024](../adr/ADR-024-the-apps-host-admits-one-application-wheel.md), and [ADR-025](../adr/ADR-025-operator-commands-run-in-a-locked-operator-profile.md):**
  in the first version all providers ship in Batten's pinned host lock. Third-party provider wheels
  and add-on locks require an explicit amendment to these ADRs.
- **[SD-043](SD-043-the-host-binds-an-applications-model-and-secrets.md) (accepted):** provides the
  first binding shape (`consumer`, `requirement`, `provider`, `placement`, `ownership`, `resource`,
  `settings`) and lookup-by-requirement rule. Two follow-up conflicts must be resolved by decision:
  (a) SD-043 leaves egress, ontology, governed data, storage, graph and messaging providers in
  `DatabricksBindings`, whereas rule 2 moves all needs to approved host settings; (b) SD-043 decision
  6 and [CONTRACT-024](../contracts/CONTRACT-024-ai-model.md) require agent aliases to run as
  `caller`, whereas a single-key gateway outside Databricks has no per-person credential.
- **[CONTRACT-001](../contracts/CONTRACT-001-public-host-api.md), [CONTRACT-003](../contracts/CONTRACT-003-composition.md), and [CONTRACT-004](../contracts/CONTRACT-004-host-profiles.md) (proposed):**
  already describe `ComponentRegistry`, module descriptors, ordered findings, `required: false`,
  and host bindings. None of those parts are built.

## 6. Open design questions

These questions are not decided by this record:

- **Third-party provider packages.** May an operator add a provider package that Batten did not
  release (for example via add-on locks and an approved entry-point group)? Deferred until after the
  first version; requires amending ADR-023, ADR-024, and ADR-025.
- **Remaining `DatabricksBindings` fields.** When and how egress, ontology, governed data, storage,
  graph, and messaging providers leave application code for the approved host document on the
  Databricks host (amending SD-043).
- **Agents on single-key gateways.** Exact amendment to SD-043 decision 6 and CONTRACT-024 so an
  agent alias can run with the application's credential plus host-set person attribution only when
  the approved host settings name a provider that declares application rights only.
- **Governed data breaking change.** How consumers using `choose_warehouse` and `warehouses` migrate
  when warehouse choice moves out of the portable governed client (plus which consumers use named
  statements or `DatabricksBindings` fields).
- **Descriptor and conformance-kit shapes.** Exact Python types, package placement (whether inside
  `batten.testing` or beside each capability), and failure semantics for undeclared optional features
  in shared conformance suites.
- **Governed SQL dialect and error codes.** Exact declaration shape for `dialect`, optional
  `decimal` representation, and whether `absent_or_denied` is added to CONTRACT-017.
- **In-memory spend fallback.** Today omitting the `model` stores component silently falls back to
  an in-memory spend store on the Databricks host; on a host outside, SD-047 forbids silent
  replacement with single-machine or test-only providers.
