---
ddx:
  id: CONTRACT-003
  type: contract
  activity: design
  authoring:
    home: repo
  links:
    - id: FEAT-009
      kind: derived_from
    - id: ADR-008
      kind: informed_by
    - id: CONTRACT-001
      kind: informed_by
  schemas:
    - id: batten.composition.payloads
      version: "0.1.0"
      title: Batten composition payloads
      path: docs/helix/02-design/schemas/composition.schema.json
      schemaFormat: json-schema
---

# CONTRACT-003: Module and application composition

**Contract ID:** CONTRACT-003
**Type:** library and declaration boundary
**Version:** proposed 0.1.0

## Purpose

Define inert module/application metadata and deterministic assessment before
provider loading, configuration effects or application execution.

## Scope and Boundaries

Batten owns module selection and capability resolution. UMF owns its envelope,
model, values, actions and sagas; this contract adds application composition.
Host policy owns allowed factories, dependencies and authority. This is a
proposed interface, not an assertion of published packages or upstream support.

## Normative Surface

The local schema owns field shape and requiredness. The following rules own
semantics and MUST be enforced in addition to schema validation.

| Element | Type / Shape | Required | Rules |
| --- | --- | --- | --- |
| ModuleDescriptor | Schema `module` | per selected module | Installed wheel metadata; exact module/version/distribution, SDK series, capability interfaces, dependencies, supported vocabularies/settings/placements and inert factory ID. No eager import to discover metadata. |
| ApplicationComposition | Schema `application` | yes | Application identity, SDK, required/optional capabilities, exact artifact inventory and inert hook bindings; optional UI artifact. Application data cannot install modules or choose privileged provider factories. |
| ArtifactRef | Schema `artifact` | per reference | ID and SHA-256 of supplied original bytes, including unknown content. No implicit network fetching. Missing bytes or digest mismatch refuse. |
| TargetRef | Schema `target` | per native target | Exact artifact/module/element plus optional member interpreted by its vocabulary. Display names and guessed latest revisions never resolve references. |
| CapabilityRequirement | Schema `requirement` | per dependency | Stable requirement ID, exact interface ID/version and required flag; optional explicit provider ID. Provider module version is separate from interface version. |
| Hook | Schema `hook` | per procedural binding | Exact handler ID/version in an admitted code catalog and native target; required capabilities. Metadata alone authorizes no code loading. |
| assess(application, modules, profile, evidence, limits) | Pure function -> Assessment | yes | Inputs are immutable copied metadata and supplied artifacts. No provider/application import, environment read, network, factory invocation or service start. |
| ValidationEvidence | Schema `evidence`; trusted build/host input | yes for referenced semantics | Source artifact digests, validator ID/version, interpreted vocabulary pins, complete/valid distinctions and known diagnostic paths. Author assertions are not trusted evidence. Native validators run outside portable core and supply exact pinned results. |
| Assessment | Schema `assessment` | yes | State is `eligible` or `refused`. Findings are ordered `{code, subject, path}` with safe IDs only. Refused has no plan. Uninterpreted optional components remain explicitly inactive in an eligible plan. |
| CompositionPlan | Schema `plan` | when eligible | ArtifactRefs for application/profile/cohort; selected provider IDs/versions and placements, dependency order and inactive requirement IDs; bound validation evidence and finite assessment limits. Hash covers a canonical UTF-8 encoding of the complete plan content except its own hash. No effect or readiness claim. |
| limits | Schema `limits`; host-supplied finite limits | yes | Positive integer `bytes`, `items` and `depth` limits for every input and traversal, including nested JSON and dependency depth. Exceeding any bound refuses with no partial plan. Deployment owners supply values. |

All declaration IDs compare exactly without normalization. Host bindings and
resolved requirements identify the exact consumer ArtifactRef plus its local
requirement ID. Local IDs alone do not resolve requirements across consumers;
array positions and display names never replace stable identity. Identity uniqueness
is scoped by application, module, requirement or control as appropriate. Exact
interface matching is the initial rule; ranges or coercions are not inferred.
SDK series follows ADR-005. A provider selection MUST satisfy the required
interface and be installed in the cohort; name equality alone is insufficient.

Resolve all required dependencies transitively. More than one matching provider
without explicit selection refuses; an explicit provider must be among the
matches. Reject cycles before effects. Stable topological order selects the
lexicographically smallest ready module ID at each step. Declarations are finite;
resolution must retain every source artifact and diagnostic basis.

Assessment limits are part of the plan and trusted policy. Any unrecognized
member of the plan, metadata projection or profile remains retained but blocks
semantic eligibility; no caller can smuggle additional execution meaning through
the permissive preservation schema.

An optional missing capability is retained inactive. An admitted operation or
required component depending on it MUST refuse. A required unknown vocabulary
blocks eligibility; unknown annotations are inert only where their owning
vocabulary explicitly says so. Never infer irrelevance from a field's spelling.

Plan canonical encoding uses JSON values only, Unicode scalar strings, no
nonfinite or numeric business values, object keys sorted by Unicode code point,
array order retained, no insignificant whitespace and UTF-8 without a byte-order
mark. Strings escape quote/backslash with their short JSON escapes, all U+0000
through U+001F controls as lowercase four-digit Unicode escapes, and emit every
other Unicode scalar literally. Integers use unsigned base-10 without leading
zeros; other JSON numeric forms are forbidden in plan metadata. Implementations
must use shared byte fixtures; language-default JSON escaping is not a
cross-language canonicalization claim. Artifact digests always
cover original bytes, not this plan encoding.

Saga targets require the exact UMF-owned declaration/profile and a separately
qualified executor capability. Batten preserves upstream results and recovery
identity without synthesizing rollback, retries or completion. Until that
pairing exists, the saga requirement refuses; unrelated applications can assess.

### Cross-application resolution evidence

CONTRACT-009 owns the optional platform ontology and service-resolution semantics.
Discovery I/O MUST occur before assessment through authenticated public provider
reads. The module supplies separate host-owned digest-covered resolution artifacts
plus generic capability/dependency metadata. ValidationEvidence.artifact references
the supplied resolution bytes, and the plan's evidence array covers them in its
hash. Evidence MUST NOT enter the immutable consumer artifact it references.
Assessment MUST verify exact evidence provenance, interface/provider/consumer pins
and the supplied dependency closure without querying the catalog or importing code.
Service binding records are module-owned meaning, not new core field types.
Host resource bindings remain CONTRACT-004's consumer ArtifactRef/requirement pairs.
Catalog, provider or deployment drift requires reassessment; eligible metadata
never proves live authorization or readiness. Explicit bindings in a core-only
host MUST satisfy equivalent evidence rules without importing the ontology module.

### Application code and exceptional platform dependencies

Manifests, UMF and UMF extensions MUST be the first authoring layer. Local
Python hooks, and local Python or TypeScript controls, MAY add detailed behavior using
language standard facilities and the selected platform's public APIs. Here, pure
Python/TypeScript means no added third-party dependency, not effect-free functions.
Effects still require declared operations and scoped host services.

Hooks are Python and run in the host's process
([SD-037](../solution-designs/SD-037-python-only-backend-with-a-locked-module-set.md)). A
hook MUST reach capabilities only through the scope-bound context the host binds to the
call, so declared operations, authorization, entitlements, the permission ledger, audit and
limits apply exactly as they do to any other execution; the deployment names hooks by operation and
the operator installs them as reviewed code, because a deployed host never takes hook code
from a bundle. A host MUST NOT run a TypeScript or JavaScript hook, MUST NOT start an
interpreter of another language, and MUST NOT run a secondary runtime or serve an
application's own server as a second, companion process beside itself (the SD-037 addendum;
an embedding application that runs in the host's process is unaffected), except for the
transitional code that SD-037 section 4 lists, which ships until the Node-free path replaces
it.
TypeScript is for controls that run in the browser. The local host's `batten.nodehook` is
transitional code that SD-037 removes.

Application-local code MUST be included in the digest-covered artifact inventory
and referenced by inert admitted entry IDs. Assessment MUST NOT import that code.
Authoring/build checks MUST inspect imports and bundled dependency provenance;
host admission MUST verify the resulting closure and evidence against its cohort.
An importable transitive package is not automatically an application public API.

A new third-party dependency MUST be treated as a platform extension, even if
bundled, vendored, fetched remotely or loaded dynamically. The owner MUST approve
its need; the host MUST explicitly admit its exact direct/transitive closure,
license/provenance, public API, capability/placement scope and compatibility
qualification. Approval alone is not execution evidence. Existing approved platform
modules remain selectable; this rule does not require reapproval of each use.
No application, renderer or local hook may invoke package installation or widen
its permissions. Unapproved closure uses `dependency_unapproved`; absent qualified
capability uses the existing capability refusal. No extension package is selected
by this design.


## Platform asset companion artifacts

CONTRACT-010 defines managed deployment packages and external resource requirements
as digest-covered companion artifacts. Application requirements use the ordinary
`batten.platform.assets/1` capability pin. Trusted owning validators project exact
manifest linkage, source closure, output/dependency pins and graph validity into
ValidationEvidence; core does not parse native sources or introduce vendor fields.
Relevant unsupported meaning refuses while preserving source bytes.
Static eligibility authorizes no deployment and proves no live resource readiness.
Operator planning/apply and host preparation are separate CONTRACT-010 boundaries.

## Precedence and Compatibility

PRD FR-34–38 governs scope; the schema governs structure and this contract owns
semantic rules. Unrecognized semantic versions do not fall back. ADR-005 governs
SDK compatibility independently of payload, module and upstream versions.
The portable runtime imports stdlib/contracts only; the owning UMF module supplies
validated metadata. Plans must be reassessed when any bound artifact or evidence changes.

## Error Semantics

| Condition | Error / Outcome | Retry | Recovery Expectation |
| --- | --- | --- | --- |
| Missing target bytes or digest mismatch | `artifact_invalid` | After repair | Preserve originals; do not execute. |
| Duplicate identity or malformed payload | `declaration_invalid` | After correction | Safe ID/path only. |
| Missing, ambiguous or incompatible provider | `capability_unavailable`, `provider_ambiguous`, `capability_incompatible` | After selection/cohort repair | No implicit install or fallback. |
| Cycle or placement mismatch | `component_cycle`, `placement_unsupported` | After profile repair | No eligible partial graph. |
| Relevant unknown or incomplete validation | `semantics_unchecked` | After exact support supplied | Retain source content. |
| Unsupported handler or dependency | `handler_unavailable`, `dependency_unapproved` | After reviewed admission | No code import to test it. |
| Exceeded finite bound | `limit_exceeded` | After bounded input/profile change | No truncated eligible plan. |

Findings sort by subject, path, then code using Unicode code-point order; duplicates
collapse by that tuple. Diagnostics contain no input values, deployment addresses,
SQL, raw exceptions, secret references or provider configuration bodies.

## Examples

```text
review-queue requires records/1 and approval/1; UI is absent.
The installed cohort offers one reviewed provider for each interface.
Assessment returns the dependency order and the exact app/profile/cohort pins.
Adding a second approval/1 provider without selecting one -> provider_ambiguous.
Adding a required UMF saga without its executor -> capability_unavailable.
```

These illustrative IDs are fabricated. A profile claiming an interface is not
native execution evidence. Structural examples are not released extension packages.

## Schema Basis

The authoritative local payload shape is
[composition.schema.json](../schemas/composition.schema.json), proposed 0.1.0.
It describes extension payloads and core metadata projections, not a replacement
UMF envelope. Inspection used UMF core 0.10.0's `spec/metamodel/umf.yaml`,
`spec/core/extension-package.schema.json`, `umf.actions` 0.1.0's schema/package,
and the medical domain-pack metadata in the local public UMF project. The source
receipt is [upstream-schema-basis.json](../schemas/upstream-schema-basis.json).

Reuse: exact document/module/element identity, extension registration, unknown
preservation, native action/handler references and independent semantic validity.
Domain packs describe business data; they do not supply application module,
host composition or UI-to-operation bindings. Those are the specific local gaps.
The inspected extension registry does not establish a released saga vocabulary.
No saga fields are introduced here.

The initial proposed document-scoped vocabularies are `batten.application`,
`batten.module`, `batten.host` and `batten.ui`, each at 0.1.0 against an explicitly
pinned supported UMF core. Their payload roots select the matching schema
`$defs` entry. Registration packages and native semantic validation must be
qualified before implementation claims. Unknown payload members remain preserved;
unknown relevant meaning blocks eligibility even when shape validation passes.
No publication or rendering support is claimed by these declarations.

### Effective semantics for verification

FR-47 tooling MUST preserve exact author intent and use-case refinements when
building the test model. Semantic definitions and hook targets MUST resolve to
pinned public upstream meanings. A declarative hook MUST expose its effects,
preconditions, transitions and outcomes to the qualified oracle; an inert code
entry alone MUST NOT establish declarative completeness. Unknown required meaning
MUST refuse semantic qualification while preserving source bytes. Test generation
and execution MUST occur outside the effect-free `assess` boundary. The existing
ValidationEvidence schema MUST NOT be treated as an execution/coverage report;
exact test-model and report formats require companion contracts.

## Precedence and Compatibility

PRD FR-34–38 governs scope; the schema governs structure and this contract owns
semantic rules. Unrecognized semantic versions do not fall back. ADR-005 governs
SDK compatibility independently of payload, module and upstream versions.
The portable runtime imports stdlib/contracts only; the owning UMF module supplies
validated metadata. Plans must be reassessed when any bound artifact or evidence changes.

## Error Semantics

| Condition | Error / Outcome | Retry | Recovery Expectation |
| --- | --- | --- | --- |
| Missing target bytes or digest mismatch | `artifact_invalid` | After repair | Preserve originals; do not execute. |
| Duplicate identity or malformed payload | `declaration_invalid` | After correction | Safe ID/path only. |
| Missing, ambiguous or incompatible provider | `capability_unavailable`, `provider_ambiguous`, `capability_incompatible` | After selection/cohort repair | No implicit install or fallback. |
| Cycle or placement mismatch | `component_cycle`, `placement_unsupported` | After profile repair | No eligible partial graph. |
| Relevant unknown or incomplete validation | `semantics_unchecked` | After exact support supplied | Retain source content. |
| Unsupported handler or dependency | `handler_unavailable`, `dependency_unapproved` | After reviewed admission | No code import to test it. |
| Exceeded finite bound | `limit_exceeded` | After bounded input/profile change | No truncated eligible plan. |

Findings sort by subject, path, then code using Unicode code-point order; duplicates
collapse by that tuple. Diagnostics contain no input values, deployment addresses,
SQL, raw exceptions, secret references or provider configuration bodies.

## Examples

```text
review-queue requires records/1 and approval/1; UI is absent.
The installed cohort offers one reviewed provider for each interface.
Assessment returns the dependency order and the exact app/profile/cohort pins.
Adding a second approval/1 provider without selecting one -> provider_ambiguous.
Adding a required UMF saga without its executor -> capability_unavailable.
```

These illustrative IDs are fabricated. A profile claiming an interface is not
native execution evidence. Structural examples are not released extension packages.

## Schema Basis

The authoritative local payload shape is
[composition.schema.json](../schemas/composition.schema.json), proposed 0.1.0.
It describes extension payloads and core metadata projections, not a replacement
UMF envelope. Inspection used UMF core 0.10.0's `spec/metamodel/umf.yaml`,
`spec/core/extension-package.schema.json`, `umf.actions` 0.1.0's schema/package,
and the medical domain-pack metadata in the local public UMF project. The source
receipt is [upstream-schema-basis.json](../schemas/upstream-schema-basis.json).

Reuse: exact document/module/element identity, extension registration, unknown
preservation, native action/handler references and independent semantic validity.
Domain packs describe business data; they do not supply application module,
host composition or UI-to-operation bindings. Those are the specific local gaps.
The inspected extension registry does not establish a released saga vocabulary.
No saga fields are introduced here.

The initial proposed document-scoped vocabularies are `batten.application`,
`batten.module`, `batten.host` and `batten.ui`, each at 0.1.0 against an explicitly
pinned supported UMF core. Their payload roots select the matching schema
`$defs` entry. Registration packages and native semantic validation must be
qualified before implementation claims. Unknown payload members remain preserved;
unknown relevant meaning blocks eligibility even when shape validation passes.
No publication or rendering support is claimed by these declarations.
